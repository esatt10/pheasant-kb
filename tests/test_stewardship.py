"""Stewardship: who added, keeps and answers for each document.

The records are written after a sync commits (``sync/provenance.py``), are
idempotent by content, heal what a dropped note or a failed batch left out,
and stay bounded so one sync cannot hold an indexer. The service
(``services/stewardship.py``) reads them on HTTP and MCP alike and lets a
source's owner confirm the steward the origin metadata suggests.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from pheasant.api.app import create_app
from pheasant.persistence import pg_driver
from pheasant.registry import source_owners
from pheasant.security.authorization import PermissionDenied
from pheasant.security.identity import Identity, bind_identity, reset_identity
from pheasant.services import ServiceContext, inventory_detail, stewardship
from pheasant.services.errors import DocumentNotFound
from pheasant.services.stewardship_errors import UnknownStewardSuggestion
from pheasant.sync import provenance

KB = "acceptance-knowledge"


@pytest.fixture()
def context(loaded_config) -> ServiceContext:
    app = create_app(config=loaded_config)
    return ServiceContext(config=app.state.config, state=app.state.state, searcher=None, graph=None)


@pytest.fixture(autouse=True)
def _empty_buffer():
    with provenance._LOCK:
        provenance._PENDING.clear()
        provenance._DROPPED.clear()
    yield
    with provenance._LOCK:
        provenance._PENDING.clear()
        provenance._DROPPED.clear()


def _as(principal: str, role: str):
    return bind_identity(Identity(principal=principal, method="entra_token", roles=(role,)))


def _engine(context: ServiceContext) -> Any:
    return SimpleNamespace(config=SimpleNamespace(knowledge_base_id=KB), state=context.state)


def _source(context: ServiceContext, name: str = "drive") -> None:
    context.state.upsert_source(name, KB, name, "gdrive", "/unused", True, {})
    context.state.conn.commit()


def _file(context: ServiceContext, source: str, path: str, sha: str = "a") -> Any:
    artifact_id = f"file:{source}:{path}:branch=main"
    context.state.replace_artifact_chunks(
        {
            "id": artifact_id,
            "source_id": source,
            "type": "document",
            "path": path,
            "relative_path": path,
            "mime_type": "text/plain",
            "size_bytes": 1,
            "sha256": sha,
            "mtime": None,
            "git_branch": None,
            "git_commit": None,
            "last_indexed_at": "2026-12-13T00:00:00+00:00",
            "status": "indexed",
            "acl": None,
        },
        [],
    )
    return SimpleNamespace(id=artifact_id, relative_path=path, sha256=sha, git_commit=None)


def _drive_meta(owner: str) -> dict[str, Any]:
    return {
        "origin": {
            "owners": [{"emailAddress": owner}],
            "modified_by": {"displayName": "Bo", "emailAddress": "BO@example.com"},
            "created_at": "2026-01-02T00:00:00Z",
            "url": "https://drive.example/d/1",
        }
    }


def _sync(context: ServiceContext, notes: list[tuple[Any, Any]], source: str = "drive") -> None:
    engine = _engine(context)
    for parsed, meta in notes:
        provenance.note(engine, source, parsed, meta)
    provenance.after_sync(engine, source, "incremental", None)


def _count(context: ServiceContext, table: str) -> int:
    return int(context.state.rows(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"])


# --- what the origin says ----------------------------------------------------


def test_origin_reads_drive_sharepoint_and_web_shapes() -> None:
    drive = provenance.origin_of({"acl": {"owners": ["Ana@Example.com"]}, "modified_time": "t1"})
    assert drive == {"owners": ["ana@example.com"], "modified_at": "t1"}

    sharepoint = provenance.origin_of(
        {
            "origin": {
                "created_by": {"user": {"email": "Cy@Example.com", "displayName": "Cy"}},
                "modified_by": {"user": {"displayName": "Dee"}},
                "url": "https://tenant.sharepoint.com/x",
            },
            "kind": "list_item",
        }
    )
    assert sharepoint["created_by"] == "cy@example.com"
    assert sharepoint["modified_by"] == "Dee"
    assert sharepoint["kind"] == "list_item"
    assert provenance.owner_of(sharepoint) == "cy@example.com"

    web = provenance.origin_of(
        {"url": "https://example.com/a", "headers": {"Last-Modified": "Mon, 01 Dec 2026"}}
    )
    assert web == {"url": "https://example.com/a", "modified_at": "Mon, 01 Dec 2026"}
    assert provenance.origin_of(None) == {}


# --- idempotent, healing, bounded ------------------------------------------------


def test_a_repeated_sync_writes_the_same_rows(context) -> None:
    _source(context)
    parsed = _file(context, "drive", "plan.md")
    _sync(context, [(parsed, _drive_meta("Ana@Example.com"))])
    first = (_count(context, "document_stewardship"), _count(context, "document_contributions"))
    row = context.state.rows("SELECT * FROM document_stewardship")[0]
    assert row["origin_owner"] == "ana@example.com"
    assert row["origin_url"] == "https://drive.example/d/1"
    # Nobody asked and the source has no owner: the region brought it in,
    # and says so rather than leaving the field empty.
    assert (row["added_by"], row["added_via"]) == ("pheasant", "region")
    assert row["last_synced_by"] == "pheasant"

    _sync(context, [(parsed, _drive_meta("Ana@Example.com"))])
    _sync(context, [(parsed, _drive_meta("Ana@Example.com"))])
    assert (
        (
            _count(context, "document_stewardship"),
            _count(context, "document_contributions"),
        )
        == first
        == (1, 1)
    )

    # A new version is a new contribution; who added it never moves.
    changed = _file(context, "drive", "plan.md", sha="b")
    token = _as("eve@example.com", "Contributor")
    try:
        _sync(context, [(changed, _drive_meta("Ana@Example.com"))])
    finally:
        reset_identity(token)
    assert _count(context, "document_contributions") == 2
    row = context.state.rows("SELECT * FROM document_stewardship")[0]
    assert row["added_via"] == "region"
    assert row["last_synced_by"] == "eve@example.com"
    assert row["content_sha256"] == "b"


def test_heal_gives_every_indexed_document_a_row(context) -> None:
    _source(context)
    for name in ("a.md", "b.md", "c.md"):
        _file(context, "drive", name)
    # No notes at all: a sync from before this existed, or a dropped buffer.
    provenance.after_sync(_engine(context), "drive", "incremental", None)
    rows = context.state.rows(
        "SELECT relative_path, last_synced_via FROM document_stewardship ORDER BY relative_path"
    )
    assert [(r["relative_path"], r["last_synced_via"]) for r in rows] == [
        ("a.md", "heal"),
        ("b.md", "heal"),
        ("c.md", "heal"),
    ]
    provenance.after_sync(_engine(context), "drive", "incremental", None)
    assert _count(context, "document_stewardship") == 3


def test_a_failed_batch_is_healed_by_the_next_pass(context, monkeypatch) -> None:
    _source(context)
    parsed = _file(context, "drive", "plan.md")
    real = provenance._write

    def broken(*args, **kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr(provenance, "_write", broken)
    _sync(context, [(parsed, _drive_meta("ana@example.com"))])  # never raises
    assert _count(context, "document_stewardship") == 0
    monkeypatch.setattr(provenance, "_write", real)
    provenance.after_sync(_engine(context), "drive", "incremental", None)
    assert _count(context, "document_stewardship") == 1


def test_the_buffer_is_bounded_and_counts_what_it_drops(context, monkeypatch) -> None:
    monkeypatch.setattr(provenance, "MAX_PENDING", 2)
    engine = _engine(context)
    for index in range(5):
        parsed = SimpleNamespace(
            id=f"file:drive:{index}.md:branch=main",
            relative_path=f"{index}.md",
            sha256="a",
            git_commit=None,
        )
        provenance.note(engine, "drive", parsed, {})
    key = (KB, "drive")
    assert len(provenance._PENDING[key]) == 2
    assert provenance._DROPPED[key] == 3


def test_a_flush_stops_at_its_deadline(context, monkeypatch) -> None:
    _source(context)
    monkeypatch.setattr(provenance, "BATCH", 1)
    notes = []
    for name in ("a.md", "b.md", "c.md"):
        parsed = _file(context, "drive", name)
        notes.append(
            {
                "artifact_id": parsed.id,
                "relative_path": name,
                "sha256": "a",
                "git_commit": None,
                "origin": {},
                "actor": None,
                "at": "2026-12-13T00:00:00+00:00",
            }
        )
    clock = [0.0]
    real = provenance._write

    def slow(*args, **kwargs):
        clock[0] += 0.6  # each batch takes most of the second the flush has
        return real(*args, **kwargs)

    monkeypatch.setattr(provenance, "_write", slow)
    monkeypatch.setattr(provenance.time, "monotonic", lambda: clock[0])
    written, left = provenance.flush(context.state, KB, "drive", notes, via="t", deadline=1.0)
    assert (written, left) == (2, 1)


def test_contributions_are_append_only(context) -> None:
    _source(context)
    _sync(context, [(_file(context, "drive", "plan.md"), {})])
    with pytest.raises(pg_driver.Error):
        context.state.execute("UPDATE document_contributions SET actor='someone-else'")
    context.state.conn.rollback()
    with pytest.raises(pg_driver.Error):
        context.state.execute("DELETE FROM document_contributions")
    context.state.conn.rollback()
    assert _count(context, "document_contributions") == 1


# --- pages kept from an answer -------------------------------------------------


@pytest.mark.parametrize("record_first", [True, False])
def test_a_kept_page_is_added_by_whoever_asked(context, record_first) -> None:
    _source(context, "web-research")
    parsed = _file(context, "web-research", "example.com/a.html")
    pages = {"https://example.com/a": "example.com/a.html"}
    if record_first:
        provenance.kept(context.state, KB, "web-research", pages, "ana@example.com")
        _sync(context, [(parsed, {"url": "https://example.com/a"})], "web-research")
    else:
        _sync(context, [(parsed, {"url": "https://example.com/a"})], "web-research")
        provenance.kept(context.state, KB, "web-research", pages, "ana@example.com")
    row = context.state.rows("SELECT added_by, added_via, origin_url FROM document_stewardship")[0]
    assert (row["added_by"], row["added_via"]) == ("ana@example.com", "web_research")
    assert row["origin_url"] == "https://example.com/a"
    # Kept twice is one record.
    provenance.kept(context.state, KB, "web-research", pages, "ana@example.com")
    kept = context.state.rows(
        "SELECT COUNT(*) AS n FROM document_contributions WHERE action='kept'"
    )
    assert int(kept[0]["n"]) == 1


# --- suggested stewards ------------------------------------------------------


def _owned_source(context: ServiceContext) -> None:
    _source(context)
    notes = [(_file(context, "drive", f"{n}.md"), _drive_meta("ana@example.com")) for n in range(3)]
    notes.append((_file(context, "drive", "other.md"), _drive_meta("cy@example.com")))
    _sync(context, notes)


def test_one_origin_owner_holding_most_of_a_source_is_suggested(context) -> None:
    _owned_source(context)
    listed = stewardship.list_suggestions(context)["suggestions"]
    assert [(s["steward"], s["confidence"], s["status"]) for s in listed] == [
        ("ana@example.com", 0.75, "suggested")
    ]
    assert "3 of 4" in listed[0]["basis"]


def test_too_few_documents_suggest_nobody(context) -> None:
    _source(context)
    _sync(context, [(_file(context, "drive", "a.md"), _drive_meta("ana@example.com"))])
    assert stewardship.list_suggestions(context)["suggestions"] == []


def test_the_owner_confirms_and_a_decision_is_never_reopened(context) -> None:
    _owned_source(context)
    source_owners.assign(context.state, "drive", "dana@example.com", None)
    suggestion = stewardship.list_suggestions(context)["suggestions"][0]

    token = _as("eve@example.com", "Contributor")
    try:
        with pytest.raises(PermissionDenied):
            stewardship.decide(context, suggestion["id"], "confirm")
    finally:
        reset_identity(token)

    token = _as("dana@example.com", "Contributor")
    try:
        done = stewardship.decide(context, suggestion["id"], "confirm")
        again = stewardship.decide(context, suggestion["id"], "confirm")
    finally:
        reset_identity(token)
    assert done["changed"] is True and done["suggestion"]["status"] == "confirmed"
    assert done["suggestion"]["decided_by"] == "dana@example.com"
    assert again["changed"] is False

    # A later sync refreshes nothing on a decided suggestion.
    _sync(context, [(_file(context, "drive", "4.md"), _drive_meta("ana@example.com"))])
    row = context.state.rows("SELECT status FROM steward_suggestions")[0]
    assert row["status"] == "confirmed"
    actions = context.state.rows(
        "SELECT action FROM audit_events WHERE action LIKE 'source.steward_%'"
    )
    assert [r["action"] for r in actions] == ["source.steward_confirmed"]

    with pytest.raises(UnknownStewardSuggestion):
        stewardship.decide(context, "nope", "confirm")


def test_documents_and_sources_carry_their_stewardship(context) -> None:
    _owned_source(context)
    detail = stewardship.document(context, "drive", "0.md")
    assert detail["stewardship"]["origin_owner"] == "ana@example.com"
    assert detail["contributions"][0]["action"] == "synced"
    with pytest.raises(DocumentNotFound):
        stewardship.document(context, "drive", "missing.md")

    source = stewardship.describe_source(context, "drive")
    assert source["documents_attributed"] == 4
    assert source["origin_owners"][0] == {"owner": "ana@example.com", "documents": 3}

    described = inventory_detail.document(context, "0.md", source_name="drive")
    assert described["document"]["stewardship"]["origin_owner"] == "ana@example.com"


def test_http_and_mcp_answer_the_same(context, loaded_config) -> None:
    from fastapi.testclient import TestClient

    from pheasant.mcp_server.tools import PheasantTools

    app = create_app(config=loaded_config)
    services = ServiceContext(
        config=app.state.config, state=app.state.state, searcher=None, graph=None
    )
    _owned_source(services)
    client = TestClient(app)
    over_http = client.get("/stewardship/suggestions").json()
    tools = PheasantTools(loaded_config)
    over_mcp = tools.stewardship(KB, action="suggestions")
    assert over_http == over_mcp
    doc_http = client.get(
        "/documents/stewardship", params={"source_name": "drive", "path": "0.md"}
    ).json()
    doc_mcp = tools.stewardship(KB, action="document", source_name="drive", path="0.md")
    assert doc_http == doc_mcp
    refused = client.post("/stewardship/suggestions/nope", json={"action": "confirm"})
    assert refused.status_code == 404
    assert "Unknown steward suggestion" in refused.text


# --- who added and who synced, everywhere it is asked ------------------------------


def _pooled_engine(context: ServiceContext) -> Any:
    # A pooled knowledge base's source lives in the region's configured one.
    return SimpleNamespace(
        config=SimpleNamespace(knowledge_base_id="pheasant-kb"), state=context.state
    )


def _receipt(context: ServiceContext, kb: str, artifact_id: str, who: str) -> None:
    context.state.execute(
        """INSERT INTO ingest_receipts(receipt_id, kb_id, idempotency_key, submission_id,
             source_name, submitted_at, updated_at, disposition, artifact_id, detail_json)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            f"r-{artifact_id}",
            kb,
            f"k-{artifact_id}",
            "s1",
            "kb-dev~uploads",
            "2026-12-13T00:00:00+00:00",
            "2026-12-13T00:00:00+00:00",
            "indexed",
            artifact_id,
            json.dumps({"submitted_by": who}),
        ),
    )
    context.state.conn.commit()


def test_an_upload_to_a_pooled_knowledge_base_names_its_submitter(context) -> None:
    source = "kb-dev~uploads"
    _source(context, source)
    parsed = _file(context, source, "notes.md")
    _receipt(context, "kb-dev", parsed.id, "evan@example.com")
    engine = _pooled_engine(context)
    provenance.note(engine, source, parsed, {})
    provenance.after_sync(engine, source, "incremental", None)
    row = context.state.rows("SELECT * FROM document_stewardship")[0]
    assert row["knowledge_base"] == "kb-dev"
    assert (row["added_by"], row["added_via"]) == ("evan@example.com", "upload")
    assert row["last_synced_by"] == "pheasant"


def test_a_queued_sync_carries_who_asked_for_it(context) -> None:
    token = _as("evan@example.com", "Contributor")
    try:
        payload = provenance.stamp({"source": "drive"})
    finally:
        reset_identity(token)
    assert payload[provenance.PAYLOAD_KEY] == "evan@example.com"
    assert (
        provenance.stamp(dict(payload, **{provenance.PAYLOAD_KEY: "kept"}))[provenance.PAYLOAD_KEY]
        == "kept"
    )
    assert provenance.stamp({}) == {}

    # The indexer, minutes later, with nobody bound: the payload says who.
    _source(context)
    parsed = _file(context, "drive", "plan.md")
    with provenance.acting_for(payload[provenance.PAYLOAD_KEY]):
        _sync(context, [(parsed, {})])
    row = context.state.rows("SELECT * FROM document_stewardship")[0]
    assert row["last_synced_by"] == "evan@example.com"
    assert (row["added_by"], row["added_via"]) == ("evan@example.com", "sync")


def test_a_sync_child_inherits_who_it_syncs_for(context, monkeypatch) -> None:
    with provenance.acting_for("evan@example.com"):
        assert provenance.child_env() == {provenance.ACTOR_ENV: "evan@example.com"}
    assert provenance.child_env() == {}
    monkeypatch.setenv(provenance.ACTOR_ENV, "evan@example.com")
    assert provenance.current_actor() == "evan@example.com"


def test_a_live_item_is_added_by_whoever_kept_it(context) -> None:
    _source(context, "live-crm")
    parsed = _file(context, "live-crm", "kept/1.md")
    _sync(context, [(parsed, {"kept_by": "Evan@Example.com"})], source="live-crm")
    row = context.state.rows("SELECT * FROM document_stewardship")[0]
    assert (row["added_by"], row["added_via"]) == ("evan@example.com", "live_source")


def test_rows_written_before_attribution_are_filled_once(context) -> None:
    source = "kb-dev~uploads"
    _source(context, source)
    parsed = _file(context, source, "notes.md")
    _receipt(context, "kb-dev", parsed.id, "evan@example.com")
    # What 2.6.0 wrote: no adder, nobody synced, the region's knowledge base.
    context.state.execute(
        """INSERT INTO document_stewardship(source_name, relative_path, knowledge_base,
             artifact_id, added_at, last_synced_via, last_synced_at, content_sha256,
             origin_json, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            source,
            "notes.md",
            "pheasant-kb",
            parsed.id,
            "t",
            "sync:incremental",
            "t",
            "a",
            "{}",
            "t",
        ),
    )
    context.state.conn.commit()
    far = provenance.time.monotonic() + 60
    assert provenance.refill(context.state, "kb-dev", source, deadline=far) == 1
    row = context.state.rows("SELECT * FROM document_stewardship")[0]
    assert row["knowledge_base"] == "kb-dev"
    assert (row["added_by"], row["added_via"]) == ("evan@example.com", "upload")
    assert row["last_synced_by"] == "pheasant"
    # Idempotent: nothing left to fill, nothing touched.
    assert provenance.refill(context.state, "kb-dev", source, deadline=far) == 0


def test_evidence_replaces_a_fallback_adder_and_a_later_sync_does_not(context) -> None:
    _source(context, "live-crm")
    parsed = _file(context, "live-crm", "kept/1.md")
    _sync(context, [(parsed, {})], source="live-crm")
    assert context.state.rows("SELECT added_via FROM document_stewardship")[0]["added_via"] == (
        "region"
    )
    with provenance.acting_for("someone@example.com"):
        _sync(context, [(parsed, {})], source="live-crm")
    assert context.state.rows("SELECT added_via FROM document_stewardship")[0]["added_via"] == (
        "region"
    )
    _sync(context, [(parsed, {"kept_by": "evan@example.com"})], source="live-crm")
    with provenance.acting_for("someone@example.com"):
        _sync(context, [(parsed, {})], source="live-crm")
    row = context.state.rows("SELECT * FROM document_stewardship")[0]
    assert (row["added_by"], row["added_via"]) == ("evan@example.com", "live_source")
    assert row["last_synced_by"] == "someone@example.com"
