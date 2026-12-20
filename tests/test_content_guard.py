"""The sensitive content guard: detectors, policy, the sync, and both surfaces.

``security/content_guard.py`` decides what a text holds; the sync
(``sync/content_guard_pass.py``) acts on it before anything is committed, and
``services/content_guard.py`` is the one implementation HTTP and MCP call.
These tests hold:

* the detectors find real values and leave placeholders and prose alone;
* a masked value never reaches a chunk the index holds, and a held document
  never reaches the index at all until someone releases it;
* GTM company research keeps business contact details (the exception) while
  secrets, identifiers and free-mail addresses stay under the policy;
* off (the standalone table) is byte-identical: no findings, no details;
* every policy change is audited, and switching something off is its own event;
* HTTP and MCP answer the same, and refuse the same.

Sample secrets are assembled at run time, so no literal credential is ever
committed to the repository.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.registry.source_registry import SourceRegistry
from pheasant.security import content_guard
from pheasant.services import ServiceContext
from pheasant.services import content_guard as guard_service
from pheasant.services.errors import InvalidRequest
from pheasant.services.ingestion import SubmissionItem, SubmissionRequest, submit
from pheasant.sync.engine import SyncEngine

# Assembled so the file holds no credential-shaped literal.
GITHUB_TOKEN = "gh" + "p_" + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA5"
AWS_KEY = "AK" + "IA" + "Q3EGRZ7NXH5W2MPL"
DB_URL = "postgresql://app:" + "Tr0ub4dor-9x" + "@db.internal:5432/app"
SSN = "123-45-" + "6789"
CARD = "4111 1111 " + "1111 1111"  # the test Visa number; Luhn-valid


def _policy(**overrides: Any) -> content_guard.Policy:
    return content_guard.policy_from(overrides)


def _scanner(policy: content_guard.Policy | None = None, exception: str | None = None):
    return content_guard.Scanner(policy or _policy(), salt="test", exception=exception)


def _detected(text: str, **kwargs: Any) -> set[str]:
    _outcome, findings = _scanner(**kwargs).check_text(text)
    return {f.detector for f in findings}


# ----------------------------------------------------------------- detectors


@pytest.mark.parametrize(
    ("text", "detector"),
    [
        (f"token = {GITHUB_TOKEN}", "github_token"),
        (f"AWS_ACCESS_KEY_ID={AWS_KEY}", "aws_access_key"),
        (f"DATABASE_URL={DB_URL}", "connection_string_password"),
        ("password: S3cure!pass#2026", "password_assignment"),
        (f"SSN {SSN} on file", "us_ssn"),
        (f"card {CARD} exp 12/29", "card_number"),
        ("IBAN GB82 WEST 1234 5698 7654 32", "iban"),
        ("Passport number: X1234567", "labelled_id_number"),
        ("write to jane.doe@acme-industrial.com", "email"),
        ("call +1 415 555 0134 today", "phone"),
        ("Date of birth: 04/12/1987", "date_of_birth"),
    ],
)
def test_each_detector_finds_a_real_value(text: str, detector: str) -> None:
    assert detector in _detected(text)


@pytest.mark.parametrize(
    "text",
    [
        "password: changeme",
        "password: ${DB_PASSWORD}",
        "api_key: <your-api-key>",
        "Set the password field to required in the form.",
        "postgresql://user:password@localhost/db",
        "Version 1.2.3 shipped on 2026-04-12 with build 20260412.",
        "Order 4111 was shipped.",
        "See page 123-45 of the manual.",
    ],
)
def test_placeholders_and_prose_are_not_findings(text: str) -> None:
    assert _detected(text) == set(), text


@pytest.mark.parametrize(
    "text",
    [
        "POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:-pheasant}",
        "password: ${DB_PASSWORD}",
        "password: $DB_PASSWORD",
        "password=%DB_PASSWORD%",
        "password: your-password",
        "password: changeme",
        "password: <password>",
        "password: xxxxxxxx",
        "password: ********",
        "password: example",
        "password: password",
        'password: ""',
        "AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE",
        "aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        # The local stack's own findings: code naming where a secret lives,
        # and a volume mounted for one, are not the secret.
        '            "api_key": credential.api_key,',
        '        _, secret = connections.named(name, providers_allowed=("google_drive",))',
        "      - pheasant-worker-secret:/run/pheasant/secrets:ro",
        "      - pheasant-worker-secret:/worker-secret",
    ],
)
def test_env_references_placeholders_and_aws_examples_are_not_findings(text: str) -> None:
    assert _detected(text) == set(), text


def test_real_looking_values_are_still_findings_beside_the_ignored_ones() -> None:
    assert "password_assignment" in _detected("password: ${A}\npassword: S3cure!pass#2026")
    assert "password_assignment" in _detected("api_key = credential.api_key\napi_key: Kq7.x9Vb2Lm")
    assert "aws_access_key" in _detected(f"AKIAIOSFODNN7EXAMPLE and {AWS_KEY}")
    secret = "aws_secret_access_key = " + "Zq8Lm2Vx9Rt4Wb7Nc1Hd5Ke3Jf6Gp0Ya" + "/Ux+SzQ3"
    assert "aws_secret_key" in _detected(secret)


def test_secrets_and_identifiers_can_never_be_allowed() -> None:
    with pytest.raises(ValueError, match="never allowed"):
        content_guard.validate_actions({"secrets": "allow"})
    with pytest.raises(ValueError, match="never allowed"):
        content_guard.validate_actions({"identifiers": "allow"})
    # A stored overlay that says so anyway (an old row, a hand edit) still masks.
    forced = content_guard.Policy(actions={"secrets": "allow", "identifiers": "allow"})
    assert forced.action("secrets") == "mask" and forced.action("identifiers") == "mask"


def test_a_custom_pattern_must_be_a_bounded_regular_expression() -> None:
    assert content_guard.validate_patterns(["PROJECT-[A-Z]+"]) == ["PROJECT-[A-Z]+"]
    for bad in (["("], ["x*"], ["a" * 201]):
        with pytest.raises(ValueError):
            content_guard.validate_patterns(bad)


def test_masking_keeps_the_text_around_the_value_and_names_the_detector() -> None:
    scanner = _scanner()
    text = f"deploy with {GITHUB_TOKEN} and then restart"
    masked, count, actions = scanner._scan_text(text, 1, {})
    assert count == 1 and actions == {"mask"}
    assert masked == "deploy with [masked:github_token] and then restart"


def test_a_finding_carries_a_salted_hash_and_never_the_value() -> None:
    _outcome, findings = _scanner().check_text(f"key {AWS_KEY}")
    (finding,) = findings
    assert AWS_KEY not in repr(finding)
    other_salt = content_guard.Scanner(_policy(), salt="another").check_text(f"key {AWS_KEY}")
    assert finding.value_hash != other_salt[1][0].value_hash


# ------------------------------------------------------------ GTM exception


def test_gtm_research_keeps_business_contacts_and_nothing_else() -> None:
    strict = _policy(actions={"contact": "mask"})
    text = (
        "Press: press@acme-industrial.com, sales +1 415 555 0134.\n"
        "Founder's personal: founder.acme@gmail.com\n"
        f"Leaked deploy key {GITHUB_TOKEN}\n"
        f"Employee SSN {SSN}\n"
    )
    plain, _n, _a = _scanner(strict)._scan_text(text, 1, {})
    assert "press@acme-industrial.com" not in plain, "contact=mask applies to other sources"

    found: dict[str, content_guard.Finding] = {}
    research, _n, _a = _scanner(strict, exception=content_guard.BUSINESS_CONTACT)._scan_text(
        text, 1, found
    )
    assert "press@acme-industrial.com" in research
    assert "+1 415 555 0134" in research
    assert "founder.acme@gmail.com" not in research, "a free-mail address is personal"
    assert GITHUB_TOKEN not in research and SSN not in research
    excepted = {f.detector for f in found.values() if f.exception}
    assert excepted == {"email", "phone"}
    assert all(f.exception == content_guard.GTM_EXCEPTION for f in found.values() if f.exception)


def test_the_gtm_exception_can_be_switched_off_workspace_wide() -> None:
    policy = _policy(actions={"contact": "mask"}, business_contact_exception=False)
    scanner = _scanner(policy, exception=content_guard.BUSINESS_CONTACT)
    masked, _n, _a = scanner._scan_text("press@acme-industrial.com", 1, {})
    assert masked == "[masked:email]"


def test_the_gtm_connector_declares_the_exception() -> None:
    gtm = pytest.importorskip("pheasant_gtm.connector")
    classes = [
        value
        for value in vars(gtm).values()
        if isinstance(value, type) and getattr(value, "content_guard_exception", None)
    ]
    assert classes and all(
        c.content_guard_exception == content_guard.BUSINESS_CONTACT for c in classes
    )


# -------------------------------------------------------------- the sync


def _region(tmp_path: Path, files: dict[str, str], guard: dict[str, Any] | None = None):
    docs = tmp_path / "workspace" / "docs"
    docs.mkdir(parents=True)
    for name, text in files.items():
        (docs / name).write_text(text, encoding="utf-8")
    data: dict[str, Any] = {
        "pheasant": {
            "name": "guard",
            "state_path": str(tmp_path / "state"),
            "workspace_root": str(tmp_path / "workspace"),
            "exports_path": str(tmp_path / "exports"),
            "defaults": "standalone",
        },
        "server": {"host": "127.0.0.1"},
        "storage": {"graph_snapshots": False},
        "sources": [{"name": "docs", "type": "markdown_folder", "path": str(docs)}],
    }
    if guard is not None:
        data["security"] = {"content_guard": guard}
    config = PheasantConfig.model_validate(data)
    engine = SyncEngine(config)
    engine.paths.ensure()
    engine.state.migrate()
    SourceRegistry(engine.config, engine.state).initialize()
    return config, engine, docs


def _context(config: Any, engine: SyncEngine) -> ServiceContext:
    return ServiceContext(
        config=config, state=engine.state, searcher=None, graph=None, engine=engine
    )


def _indexed_text(engine: SyncEngine) -> str:
    rows = engine.state.rows("SELECT text FROM chunks_fts")
    return "\n".join(str(r["text"]) for r in rows)


FILES = {
    "deploy.md": (
        "# Deploying\n\n"
        f"Export the token {GITHUB_TOKEN} before you run the job.\n\n"
        f"The database is at {DB_URL}.\n\n"
        "Questions go to ops@acme-industrial.com.\n"
    ),
    "plain.md": "# Plain\n\nNothing sensitive lives here.\n",
}


def test_off_by_default_the_index_is_what_it_always_was(tmp_path: Path) -> None:
    _config, engine, _docs = _region(tmp_path, FILES)
    try:
        result = engine.sync_source("docs", "full")
        assert result.indexed_artifacts == 2
        assert GITHUB_TOKEN in _indexed_text(engine)
        assert not any(k.startswith("guard_") for k in result.details)
        assert engine.state.rows("SELECT 1 FROM guard_findings") == []
    finally:
        engine.close()


def test_a_masked_value_never_reaches_the_index(tmp_path: Path) -> None:
    config, engine, _docs = _region(tmp_path, FILES, {"enabled": True})
    try:
        result = engine.sync_source("docs", "full")
        assert result.indexed_artifacts == 2
        indexed = _indexed_text(engine)
        assert GITHUB_TOKEN not in indexed and "Tr0ub4dor-9x" not in indexed
        assert "[masked:github_token]" in indexed
        assert "[masked:connection_string_password]" in indexed
        assert "ops@acme-industrial.com" in indexed, "contact is recorded, not masked"
        assert result.details["guard_masked"] == {"documents": 1, "values": 2}
        # Nor in the graph: no node carries it either.
        nodes = engine.state.rows(
            "SELECT 1 FROM graph_nodes WHERE attrs LIKE ? OR label LIKE ?",
            (f"%{GITHUB_TOKEN}%", f"%{GITHUB_TOKEN}%"),
        )
        assert nodes == []

        listed = guard_service.list_findings(_context(config, engine))
        (doc,) = listed["documents"]
        assert doc["relative_path"] == "deploy.md" and doc["severity"] == "high"
        assert {f["detector"] for f in doc["findings"]} == {
            "github_token",
            "connection_string_password",
            "email",
        }
        assert listed["values_stored"] is False
        assert GITHUB_TOKEN not in repr(listed)

        # An unchanged re-sync reads nothing and keeps the findings.
        again = engine.sync_source("docs", "incremental")
        assert again.indexed_artifacts == 0
        assert guard_service.list_findings(_context(config, engine))["total"] == 1
    finally:
        engine.close()


def test_reading_or_exporting_a_masked_document_never_serves_its_file(tmp_path: Path) -> None:
    import base64
    import io
    import zipfile

    from pheasant.services import source_browser, source_export

    config, engine, _docs = _region(tmp_path, FILES, {"enabled": True})
    context = _context(config, engine)
    try:
        engine.sync_source("docs", "full")
        read = source_browser.read_document(
            context, source_browser.ReadRequest(path="deploy.md", source_name="docs")
        )
        assert read["content_origin"] == "masked"
        assert "[masked:github_token]" in read["content"]
        assert GITHUB_TOKEN not in repr(read)
        plain = source_browser.read_document(
            context, source_browser.ReadRequest(path="plain.md", source_name="docs")
        )
        assert plain["content_origin"] == "file", "an unflagged document reads as before"

        part = source_export.export_source(
            context, source_export.ExportRequest(source_name="docs", format="zip")
        )
        archive = zipfile.ZipFile(io.BytesIO(base64.b64decode(part["content"])))
        everything = b"".join(archive.read(name) for name in archive.namelist())
        assert GITHUB_TOKEN.encode() not in everything
        assert b"[masked:github_token]" in everything
    finally:
        engine.close()


def test_fixing_a_document_clears_its_findings(tmp_path: Path) -> None:
    config, engine, docs = _region(tmp_path, FILES, {"enabled": True})
    try:
        engine.sync_source("docs", "full")
        (docs / "deploy.md").write_text("# Deploying\n\nRead the token from the vault.\n")
        engine.sync_source("docs", "incremental")
        assert guard_service.list_findings(_context(config, engine))["total"] == 0
    finally:
        engine.close()


def test_a_connector_that_declares_the_exception_keeps_business_contacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine reads the exception off the connector, as GTM's declares it."""

    from pheasant.sync.connectors import FilesystemConnector

    page = (
        "# Acme Industrial\n\n"
        "Sales: sales@acme-industrial.com or +1 415 555 0134.\n"
        "Head office: 1 Market Street, San Francisco.\n"
        "Founder (personal): founder.acme@gmail.com\n"
        f"Leaked key {GITHUB_TOKEN}\n"
    )
    guard = {"enabled": True, "actions": {"contact": "mask"}}
    monkeypatch.setattr(
        FilesystemConnector,
        "content_guard_exception",
        content_guard.BUSINESS_CONTACT,
        raising=False,
    )
    config, engine, _docs = _region(tmp_path, {"acme.md": page}, guard)
    try:
        result = engine.sync_source("docs", "full")
        indexed = _indexed_text(engine)
        assert "sales@acme-industrial.com" in indexed
        assert "+1 415 555 0134" in indexed and "1 Market Street" in indexed
        assert "founder.acme@gmail.com" not in indexed
        assert GITHUB_TOKEN not in indexed
        assert result.details["guard_exception"]["exception"] == content_guard.GTM_EXCEPTION
        assert result.details["guard_exception"]["findings"] == 2
        listed = guard_service.list_findings(_context(config, engine), exception=True)
        (doc,) = listed["documents"]
        excepted = {f["detector"] for f in doc["findings"] if f.get("exception")}
        assert excepted == {"email", "phone"}
        assert "kept under the business contact exception" in doc["meaning"]
    finally:
        engine.close()


def test_a_held_document_stays_out_until_released_and_erase_keeps_it_out(
    tmp_path: Path,
) -> None:
    files = {**FILES, "plan.md": "# Plan\n\nCodename PROJECT-NIGHTJAR ships in May.\n"}
    config, engine, _docs = _region(
        tmp_path, files, {"enabled": True, "custom_patterns": ["PROJECT-[A-Z]+"]}
    )
    context = _context(config, engine)
    try:
        result = engine.sync_source("docs", "full")
        assert result.details["guard_held"]["documents"] == [
            {"relative_path": "plan.md", "outcome": "hold"}
        ]
        assert "NIGHTJAR" not in _indexed_text(engine)
        assert (
            engine.state.rows("SELECT 1 FROM artifacts WHERE relative_path=?", ("plan.md",)) == []
        )

        with pytest.raises(InvalidRequest, match="only a held document"):
            guard_service.resolve(
                context, source_name="docs", relative_path="deploy.md", action="release"
            )
        receipt = guard_service.resolve(
            context, source_name="docs", relative_path="plan.md", action="release", note="ok"
        )
        assert receipt["action"] == "release"
        engine.sync_source("docs", "incremental")
        assert "NIGHTJAR" in _indexed_text(engine), "released: indexed as decided"

        erased = guard_service.resolve(
            context, source_name="docs", relative_path="plan.md", action="erase"
        )
        assert erased["result"].startswith("erased")
        engine.sync_source("docs", "full")
        assert "NIGHTJAR" not in _indexed_text(engine), "erased: kept out of every sync"

        events = {
            r["action"]
            for r in engine.state.rows(
                "SELECT action FROM audit_events WHERE action LIKE ?", ("content_guard.%",)
            )
        }
        assert {"content_guard.release", "content_guard.erase"} <= events
    finally:
        engine.close()


def test_a_blocked_submission_is_refused_at_the_door(tmp_path: Path) -> None:
    config, engine, _docs = _region(
        tmp_path, {}, {"enabled": True, "actions": {"secrets": "block"}}
    )
    try:
        outcome = submit(
            _context(config, engine),
            SubmissionRequest(
                items=[
                    SubmissionItem("notes/ok.md", b"# Fine\n\nnothing here\n"),
                    SubmissionItem("notes/leak.md", f"key {AWS_KEY}\n".encode()),
                ]
            ),
        )
        (rejected,) = outcome["rejected"]
        assert rejected["error_code"] == "CONTENT_GUARD_BLOCKED"
        assert "leak.md" in rejected["detail"]["reason"]
        assert "aws_access_key" in rejected["detail"]["reason"]
        assert AWS_KEY not in repr(outcome)
        (accepted,) = outcome["accepted"]
        assert accepted["detail"]["relative_path"].endswith("ok.md")
    finally:
        engine.close()


def test_scanning_records_what_was_indexed_before_the_guard(tmp_path: Path) -> None:
    config, engine, _docs = _region(tmp_path, FILES)
    try:
        engine.sync_source("docs", "full")
        context = _context(config, engine)
        guard_service.update_policy(context, {"enabled": True}, "admin")
        scanned = guard_service.scan_indexed(context)
        assert scanned["scanned"] == 2 and scanned["flagged"] == 1
        (doc,) = guard_service.list_findings(context)["documents"]
        assert doc["outcome"] == "indexed_unmasked"
        assert GITHUB_TOKEN in _indexed_text(engine), "a scan changes nothing in the index"
        engine.sync_source("docs", "full")
        assert GITHUB_TOKEN not in _indexed_text(engine), "a full sync masks it"
    finally:
        engine.close()


# ---------------------------------------------------- policy and the audit


def test_weakening_the_policy_is_its_own_audit_event(tmp_path: Path) -> None:
    config, engine, _docs = _region(tmp_path, {}, {"enabled": True})
    context = _context(config, engine)
    try:
        described = guard_service.update_policy(
            context, {"actions": {"contact": "mask"}, "disabled": ["phone"]}, "admin"
        )
        assert described["actions"]["contact"] == "mask"
        assert described["disabled"] == ["phone"]
        guard_service.update_policy(context, {"business_contact_exception": False}, "admin")
        guard_service.update_policy(context, {"enabled": False}, "admin")
        rows = engine.state.rows(
            "SELECT action, details_json FROM audit_events WHERE action LIKE ? ORDER BY created_at",
            ("content_guard.%",),
        )
        actions = [r["action"] for r in rows]
        assert actions.count("content_guard.policy_changed") == 3
        assert "content_guard.exception_changed" in actions
        weakened = [r for r in rows if r["action"] == "content_guard.weakened"]
        assert len(weakened) == 2  # the detector switched off, then the guard
        assert '"guard": "off"' in weakened[-1]["details_json"]
        with pytest.raises(InvalidRequest, match="never allowed"):
            guard_service.update_policy(context, {"actions": {"secrets": "allow"}}, "admin")
        with pytest.raises(InvalidRequest, match="unknown content guard setting"):
            guard_service.update_policy(context, {"mode": "on"}, "admin")
    finally:
        engine.close()


# ------------------------------------------------------------ both surfaces


def test_http_and_mcp_read_and_refuse_alike(tmp_path: Path) -> None:
    config, engine, _docs = _region(tmp_path, FILES, {"enabled": True})
    try:
        engine.sync_source("docs", "full")
        kb = config.knowledge_base_id
        client = TestClient(create_app(config, config_path=tmp_path / "pheasant.yaml"))
        tools = PheasantTools(config)

        http_policy = client.get("/guard/policy").json()
        mcp_policy = tools.set_guard_policy(kb)
        assert http_policy == mcp_policy
        assert http_policy["exception"]["name"] == content_guard.GTM_EXCEPTION

        http_found = client.get("/guard/findings").json()
        mcp_found = tools.list_sensitive_findings(kb)
        assert http_found == mcp_found and http_found["total"] == 1

        bad = {"actions": {"identifiers": "allow"}}
        refused = client.put("/guard/policy", json=bad)
        assert refused.status_code == 422
        with pytest.raises(ValueError) as mcp_refusal:
            tools.set_guard_policy(kb, bad)
        reason = str(mcp_refusal.value)
        assert "never allowed" in reason and reason in refused.text

        unknown = client.post(
            "/guard/findings/resolve",
            json={"source_name": "docs", "path": "plain.md", "action": "dismiss"},
        )
        assert unknown.status_code == 404
    finally:
        engine.close()


def test_a_document_whose_findings_were_all_kept_is_not_called_masked() -> None:
    """Found on prod: GTM pages whose phone numbers were kept under the
    exception were listed as "indexed with sensitive values masked"."""

    from pheasant.services.content_guard import _meaning

    kept = [{"detector": "phone", "action": "mask", "exception": "gtm_business_contact"}]
    assert "masked" not in _meaning("index", kept)
    assert "business contact exception" in _meaning("index", kept)
    both = kept + [{"detector": "github_token", "action": "mask", "exception": None}]
    assert "masked" in _meaning("index", both)
    assert _meaning("hold", kept).startswith("held out")


@pytest.mark.parametrize(("outcome", "code"), [("masked", "masked"), ("flagged", "recorded")])
def test_a_masked_or_recorded_value_is_a_neutral_mark_not_a_warning(
    outcome: str, code: str
) -> None:
    from pheasant.sync.health import file_quality

    quality = file_quality(
        held=True, chunks=3, tokens=400, sensitive={"count": 2, "outcome": outcome}
    )
    assert quality["status"] == "ok"
    assert [(f["code"], f["severity"]) for f in quality["flags"]] == [(code, "info")]
    assert quality["flags"][0]["reason"]


def test_held_and_blocked_findings_still_make_the_file_an_error() -> None:
    from pheasant.sync.health import file_quality

    for outcome in ("held", "blocked"):
        quality = file_quality(held=False, sensitive={"count": 1, "outcome": outcome})
        assert quality["status"] == "error"
        assert quality["flags"][-1]["severity"] == "error"
    unmasked = file_quality(
        held=True, chunks=3, tokens=400, sensitive={"count": 1, "outcome": "indexed_unmasked"}
    )
    assert unmasked["status"] == "warning"
    # A real problem beside a mark still sets the status, and the mark stays.
    mixed = file_quality(held=True, chunks=0, sensitive={"count": 1, "outcome": "masked"})
    assert mixed["status"] == "warning"
    assert {f["code"] for f in mixed["flags"]} == {"no_text", "masked"}
