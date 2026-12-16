"""Team ready: answers follow sharing, team spaces, verified answers, audit trail.

Each part reuses something the region already had: the ACL filter reads the
sharing a connector already lists, a team space is a pooled knowledge base
with member grants, a verification rides a watched question's re-check, and
the audit trail is one append-only table.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pheasant.api.app import create_app
from pheasant.persistence import access_grants, pg_driver
from pheasant.registry import source_owners
from pheasant.security import acl
from pheasant.services import (
    ServiceContext,
    audit,
    team,
    verification,
    watch_notices,
    watch_recheck,
    watches,
)
from pheasant.services.errors import InvalidRequest
from pheasant.sync import permissions

KB = "acceptance-knowledge"


@pytest.fixture()
def context(loaded_config) -> ServiceContext:
    app = create_app(config=loaded_config)
    return ServiceContext(config=app.state.config, state=app.state.state, searcher=None, graph=None)


def _drive_source(context: ServiceContext, name: str = "drive") -> None:
    context.state.upsert_source(name, KB, name, "gdrive", "/unused", True, {})
    context.state.conn.commit()


def _file(context: ServiceContext, source: str, path: str, acl_doc: str | None) -> None:
    context.state.replace_artifact_chunks(
        {
            "id": f"file:{source}:{path}:branch=main",
            "source_id": source,
            "type": "document",
            "path": path,
            "relative_path": path,
            "mime_type": "text/plain",
            "size_bytes": 1,
            "sha256": "a",
            "mtime": None,
            "git_branch": None,
            "git_commit": None,
            "last_indexed_at": "2026-12-13T00:00:00+00:00",
            "status": "indexed",
            "acl": acl_doc,
        },
        [],
    )


def _acl_of(context: ServiceContext, source: str, path: str) -> dict | None:
    rows = context.state.rows(
        "SELECT acl FROM artifacts WHERE source_id=? AND relative_path=?", (source, path)
    )
    return json.loads(rows[0]["acl"]) if rows and rows[0]["acl"] else None


# --- answers follow sharing --------------------------------------------------


def test_drive_sharing_becomes_principals() -> None:
    doc = acl.normalize_acl(
        "gdrive",
        {
            "owners": ["Ana@Example.com"],
            "permissions": [
                {"type": "user", "emailAddress": "bo@example.com", "role": "reader"},
                {"type": "group", "emailAddress": "Finance@Example.com", "role": "reader"},
                {"type": "domain", "domain": "example.com", "role": "reader"},
            ],
        },
    )
    assert doc == {
        "allow": ["domain:example.com", "group:finance@example.com", "user:ana@example.com"]
        + ["user:bo@example.com"],
        "public": False,
    }
    anyone = acl.normalize_acl("gdrive", {"permissions": [{"type": "anyone"}]})
    assert anyone == {"allow": [], "public": True}


def test_a_group_member_reads_and_others_are_counted_as_withheld() -> None:
    doc = json.dumps(
        acl.normalize_acl(
            "gdrive", {"permissions": [{"type": "group", "emailAddress": "finance@example.com"}]}
        )
    )
    member = acl.expand_principal("user:cy@example.com", ["group:finance@example.com"], None)
    stranger = acl.expand_principal("user:dee@other.org", [], None)
    assert acl.is_allowed(doc, member, default_public=False)
    assert not acl.is_allowed(doc, stranger, default_public=False)
    assert acl.withheld({"a": doc, "b": None}, stranger, default_public=True) == 1
    signed_in = acl.expand_principal("cy@example.com", ["group:finance@example.com"], None)
    assert "user:cy@example.com" in signed_in, "a sign-in name matches a user: share"


def test_a_domain_share_admits_everyone_at_that_domain() -> None:
    doc = json.dumps(
        acl.normalize_acl("gdrive", {"permissions": [{"type": "domain", "domain": "example.com"}]})
    )
    assert acl.is_allowed(
        doc, acl.expand_principal("user:eve@example.com", [], None), default_public=False
    )
    assert not acl.is_allowed(
        doc, acl.expand_principal("user:eve@evil.com", [], None), default_public=False
    )


def test_a_permission_refresh_rewrites_only_files_whose_sharing_moved(context) -> None:
    _drive_source(context)
    shared = acl.normalize_acl("gdrive", {"owners": ["ana@example.com"]})
    _file(context, "drive", "plan.docx", json.dumps(shared, sort_keys=True))
    _file(context, "drive", "notes.docx", json.dumps(shared, sort_keys=True))
    items = [
        SimpleNamespace(
            relative_path="plan.docx", metadata={"acl": {"owners": ["ana@example.com"]}}
        ),
        SimpleNamespace(
            relative_path="notes.docx",
            metadata={"acl": {"owners": ["ana@example.com"], "permissions": [{"type": "anyone"}]}},
        ),
    ]
    first = permissions.refresh(context.state, "drive", "gdrive", items)
    assert first == {"permissions": {"files": 2, "changed": 1}}
    assert _acl_of(context, "drive", "notes.docx")["public"] is True
    assert _acl_of(context, "drive", "plan.docx")["public"] is False

    again = permissions.refresh(context.state, "drive", "gdrive", items)
    assert again["permissions"]["changed"] == 0, "unchanged sharing writes nothing"
    described = permissions.describe(context.state, context.config, "drive", "gdrive")
    assert described is not None and described["files"] == 2
    assert permissions.refresh(context.state, "notes", "markdown_folder", items) == {}


def test_a_refresh_is_refused_for_a_source_without_sharing(context) -> None:
    with pytest.raises(InvalidRequest, match="no sharing"):
        team.permission_refresh(context, "architecture-notes")
    _drive_source(context)
    assert team.permission_refresh(context, "drive") == {"source": "drive", "mode": "incremental"}
    assert audit.list_events(context.state, action="source.permissions_refresh")["events"]


# --- team spaces and owners --------------------------------------------------


def test_a_source_owner_is_set_shown_and_audited(context) -> None:
    _drive_source(context)
    assert team.source_block(context, "drive", "gdrive")["owner"] is None
    team.set_owner(context, "drive", "Ana@Example.com")
    assert source_owners.get(context.state, "drive")["owner"] == "ana@example.com"
    block = team.source_block(context, "drive", "gdrive")
    assert block["owner"] == "ana@example.com"
    event = audit.list_events(context.state, action="source.owner_set")["events"][0]
    assert event["entity_id"] == "drive"
    assert event["details"]["owner"] == "ana@example.com"
    with pytest.raises(InvalidRequest):
        team.set_owner(context, "drive", "not an email")
    from pheasant.registry.source_registry import SourceRegistry

    listed = SourceRegistry(context.config, context.state).list_sources()
    assert [s["owner"] for s in listed if s["name"] == "drive"] == ["ana@example.com"]


def _as(principal: str, role: str):
    from pheasant.security.identity import Identity, bind_identity

    return bind_identity(Identity(principal=principal, method="entra_token", roles=(role,)))


def test_a_members_space_is_seen_by_its_owner_and_members_only(context) -> None:
    from pheasant.security.identity import reset_identity
    from pheasant.services import kb_members, kb_scope
    from pheasant.services import knowledge_bases as kb_service

    token = _as("ana@example.com", "Contributor")
    try:
        kb_service.create(
            context, kb_service.CreateRequest(name="team-space", visibility="members")
        )
        kb_members.add_member(context, "team-space", "Dana@Example.com")
        listed = kb_members.list_members(context, "team-space")
        assert [m["member"] for m in listed["members"]] == ["ana@example.com", "dana@example.com"]
    finally:
        reset_identity(token)

    row = kb_scope.lifecycle_row(context.state, "team-space")
    assert row["visibility"] == "members" and row["owner"] == "ana@example.com"
    for who, sees in (("dana@example.com", True), ("eve@example.com", False)):
        token = _as(who, "Reader")
        try:
            assert kb_scope.visible(row, context.state) is sees, who
        finally:
            reset_identity(token)

    snapshot = access_grants.snapshot(context.state, "team-space")
    assert not snapshot.by_email, "a team membership never grants a region role"
    assert audit.list_events(context.state, action="knowledge_base.member_added")["events"]

    token = _as("ana@example.com", "Contributor")
    try:
        kb_members.remove_member(context, "team-space", "dana@example.com")
    finally:
        reset_identity(token)
    token = _as("dana@example.com", "Reader")
    try:
        assert kb_scope.visible(row, context.state) is False
    finally:
        reset_identity(token)


# --- audit trail -------------------------------------------------------------


def test_audit_events_list_filter_and_export(context) -> None:
    audit.record(
        context.state, "access.granted", "grant", "dana@example.com", actor="ana@example.com"
    )
    audit.record(context.state, "source.registered", "source", "docs", actor="ana@example.com")
    audit.record(context.state, "extension.run_started", "run", "r1", actor="bo@example.com")

    everything = audit.list_events(context.state)["events"]
    assert [e["action"] for e in everything][:3] == [
        "extension.run_started",
        "source.registered",
        "access.granted",
    ]
    assert len(audit.list_events(context.state, actor="ana@example.com")["events"]) == 2
    assert len(audit.list_events(context.state, action_prefix="extension.")["events"]) == 1

    csv = audit.export_events(context.state, format="csv", entity_type="source")
    assert csv["media_type"].startswith("text/csv")
    assert "source.registered" in csv["content"] and "access.granted" not in csv["content"]
    jsonl = audit.export_events(context.state, format="jsonl")
    lines = [json.loads(line) for line in jsonl["content"].splitlines() if line]
    assert {line["action"] for line in lines} >= {"access.granted", "source.registered"}


def test_the_audit_table_refuses_change(context) -> None:
    audit.record(context.state, "source.removed", "source", "docs", actor="ana@example.com")
    for statement in ("UPDATE audit_events SET actor='x'", "DELETE FROM audit_events"):
        with pytest.raises(pg_driver.Error):
            context.state.execute(statement)
        context.state.conn.rollback()
    assert audit.list_events(context.state, action="source.removed")["events"]


def test_no_statement_in_the_tree_updates_or_deletes_audit_events() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "pheasant"
    pattern = re.compile(r"(UPDATE\s+audit_events|DELETE\s+FROM\s+audit_events)", re.I)
    offenders = [
        str(path)
        for path in root.rglob("*.py")
        if pattern.search(path.read_text(encoding="utf-8")) and path.name != "team_schema.py"
    ]
    assert offenders == []


# --- verified answers --------------------------------------------------------


@pytest.fixture()
def answering(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from pheasant.assistant import chat

    box: dict[str, Any] = {"answer": "Refunds take 5 days [1]."}

    def answer(question: str, **_kwargs: Any) -> dict[str, Any]:
        return {
            "question": question,
            "answer": box["answer"],
            "answer_mode": "llm",
            "route": {"intent": "lookup"},
            "citations": [{"index": 1, "source_id": "docs", "relative_path": "refunds.md"}],
            "steps": [],
            "visual": {"status": "none"},
        }

    monkeypatch.setattr(chat, "answer_question", answer)
    return box


@pytest.fixture()
def evidence(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    box: dict[str, Any] = {
        "entries": [
            {
                "document": "file:docs:refunds.md:branch=main",
                "source": "docs",
                "path": "refunds.md",
                "sha256": "a",
                "chunks": ["c1"],
            }
        ]
    }
    monkeypatch.setattr(watch_recheck, "evidence", lambda *_args: [dict(e) for e in box["entries"]])
    return box


def test_a_verified_answer_lapses_when_its_evidence_changes(context, answering, evidence) -> None:
    question = "How long do refunds take?"
    watch = watches.watch(
        context, watches.WatchRequest(question=question, principal="ana@example.com")
    )
    with pytest.raises(InvalidRequest):
        verification.verify(context, watch["id"], days=7, principal="ana@example.com")

    verified = verification.verify(context, watch["id"], days=90, principal="ana@example.com")
    block = verified["verification"]
    assert block["state"] == "verified" and block["by"] == "ana@example.com" and block["until"]
    assert verification.for_question(context, "how long do REFUNDS take?")["state"] == "verified"
    assert watches.get_watch(context, watch["id"], "ana@example.com")["verification"]["state"] == (
        "verified"
    )

    evidence["entries"][0]["sha256"] = "b"
    answering["answer"] = "Refunds take 10 days [1]."
    watch_recheck.recheck(context, {"docs"})

    lapsed = verification.for_question(context, question)
    assert lapsed["state"] == "needs_recheck"
    told = watch_notices.list_notices(context, "ana@example.com")["notices"]
    assert any(n["reason"] == "verification_lapsed" for n in told)
    listing = verification.list_verifications(context)["verifications"]
    assert listing[0]["verification"]["state"] == "needs_recheck"
    actions = {
        e["action"] for e in audit.list_events(context.state, entity_type="artifact")["events"]
    }
    assert {"answer.verified", "answer.verification_lapsed"} <= actions

    removed = verification.unverify(context, watch["id"], principal="ana@example.com")
    assert removed["removed"] is True
    assert verification.for_question(context, question) is None


def test_an_unverified_question_carries_no_block(context, answering, evidence) -> None:
    assert verification.for_question(context, "Anything at all?") is None
