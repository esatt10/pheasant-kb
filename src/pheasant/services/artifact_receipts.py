"""Operation-bound receipts for fleet report publication and suppression."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import commit_fence
from pheasant.security.acl import expand_principal, is_allowed
from pheasant.security.identity import current_identity, effective_principal
from pheasant.services import artifact_scope, visibility
from pheasant.services.artifact_files import INDEX_FILE
from pheasant.services.errors import ArtifactNotFound


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _subject() -> str:
    user = current_identity()
    if user is None:
        return _hash("local")
    return _hash(json.dumps([user.tenant_id, user.principal, user.is_person]))


def issue(context: Any, revision: str, folder: str, artifact_id: str, page: str | None) -> dict:
    """Called in the transaction that saves the intent, before waking the writer."""
    seq = commit_fence.issue(context.state)
    context.state.conn.execute(
        "INSERT INTO artifact_receipts(kb_id,revision,seq,subject,target,artifact_id,digest,"
        "outcome,created_at) VALUES(?,?,?,?,?,?,?,'received',?)",
        (
            context.knowledge_base(),
            revision,
            seq,
            _subject(),
            _hash(folder),
            artifact_id,
            _hash(page) if page is not None else None,
            datetime.now(UTC).isoformat(),
        ),
    )
    return visibility.Token(artifact_scope.source_of(context), seq, revision).as_dict()


def _published(context: Any, kb: str, token: visibility.Token, row: Any) -> str:
    saved = context.state.rows(
        "SELECT payload_json,archived_at,owner FROM saved_artifacts WHERE kb_id=? AND id=?",
        (kb, row["artifact_id"]),
    )
    if not saved or saved[0]["archived_at"] or context.state.source_removed(token.source_id):
        return "superseded"
    payload = json.loads(saved[0]["payload_json"])
    who = effective_principal(None)
    if payload.get("scope", "org") != "org" and saved[0]["owner"] != who:
        raise ArtifactNotFound("receipt")
    folder = payload["folder"]
    if _hash(folder) != row["target"]:
        return "superseded"
    docs = context.state.rows(
        "SELECT a.sha256,a.acl,EXISTS(SELECT 1 FROM chunks c WHERE c.artifact_id=a.id) AS indexed"
        " FROM artifacts a WHERE a.source_id=? AND a.relative_path=?",
        (token.source_id, f"{folder}/{INDEX_FILE}"),
    )
    if len(docs) != 1:
        return "failed"
    doc = docs[0]
    security = context.config.security
    if security.acl_enforced and not is_allowed(
        doc["acl"],
        expand_principal(who, None, security.groups),
        default_public=security.default_visibility == "public",
    ):
        raise ArtifactNotFound("receipt")
    if doc["sha256"] != row["digest"]:
        return "superseded"
    return "searchable" if doc["indexed"] else "failed"


def status(context: Any, kb: str, token: visibility.Token) -> dict:
    state = context.state
    if token.source_id != artifact_scope.source_for(kb, context.config.knowledge_base_id):
        raise ArtifactNotFound("receipt")
    rows = state.rows(
        "SELECT r.*,o.last_error FROM artifact_receipts r LEFT JOIN artifact_outbox o"
        " ON o.kb_id=r.kb_id AND o.revision=r.revision"
        " WHERE r.kb_id=? AND r.revision=? AND r.seq=? AND r.subject=?",
        (kb, token.operation, token.seq, _subject()),
    )
    if not rows:
        raise ArtifactNotFound("receipt")
    row = rows[0]
    outcome = row["outcome"]
    mark = commit_fence.watermark(state, context.config.knowledge_base_id, token.source_id)
    version = row["lance_version"]
    store = visibility._vector_store(context)
    ready = False
    if outcome in ("projected", "removed"):
        rebuilding = state.get_fingerprint(
            commit_fence.FULL_RESUME_SCOPE.format(name=token.source_id)
        )
        if outcome == "projected" and mark:
            version = mark.get("lance_version") or version
        ready = (not context.config.search.embeddings.enabled and store is None) or (
            store is not None and version is not None and bool(store.covers(version))
        )
        if rebuilding or not ready:
            outcome = "received"
        elif outcome == "projected":
            outcome = (
                _published(context, kb, token, row)
                if mark and mark["seq"] >= token.seq
                else "received"
            )
    elif row["last_error"]:
        outcome = "failed"
    return {
        "knowledge_base": kb,
        "token": token.as_dict(),
        "state": outcome,
        "visible": outcome == "searchable",
        "watermark": mark,
        "vectors": {"lance_version": version, "ready": ready},
        "links": visibility.links(context, token.source_id),
    }
