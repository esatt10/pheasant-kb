from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from pheasant.persistence import change_events, reliance
from pheasant.services import ServiceContext
from pheasant.services.errors import EvidenceUnknown
from pheasant.services.watches import (
    ACTIVE,
    ANONYMOUS,
    CONSUMER,
    EVIDENCE_HITS,
    MAX_ANSWER_CHARS,
    _answer,
    _answer_fields,
    _in,
    _kb,
    _now,
    _ordered_id,
    _version,
    enabled,
)

logger = logging.getLogger(__name__)


class ChangedMeanwhile(RuntimeError): ...


def _sources_of(citations: list[dict[str, Any]] | None) -> list[str]:
    from pheasant.services.artifacts import is_artifacts_source

    seen: list[str] = []
    for citation in citations or []:
        source = citation.get("source_id") or citation.get("source")
        if source and not is_artifacts_source(source) and source not in seen:
            seen.append(str(source))
    return seen


def evidence(
    context: ServiceContext,
    question: str,
    principal: str | None,
    sources: list[str],
    scope: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    from pheasant.services import retrieval

    found = retrieval.search(
        context,
        retrieval.SearchRequest(
            query=question,
            max_results=EVIDENCE_HITS,
            principal=None if principal == ANONYMOUS else principal,
            artifacts="exclude",
            source_names=list(sources) or None,
            complete=True,
            **(scope or {}),
        ),
    )
    if found.get("arms_skipped"):
        raise EvidenceUnknown(found["arms_skipped"])
    hits = found.get("results") or []
    documents = [str(h.get("artifact_id")) for h in hits if h.get("artifact_id")]
    shas: dict[str, Any] = {}
    if documents:
        unique = sorted(set(documents))
        shas = {
            str(r["id"]): r["sha256"]
            for r in context.state.rows(
                f"SELECT id, sha256 FROM artifacts WHERE id IN ({_in(unique)})", tuple(unique)
            )
        }
    entries: dict[str, dict[str, Any]] = {}
    for hit in hits:
        document = str(hit.get("artifact_id") or hit.get("node_id") or "")
        if not document:
            continue
        entry = entries.setdefault(
            document,
            {
                "document": document,
                "source": hit.get("source_id") or hit.get("source_name"),
                "path": hit.get("relative_path") or hit.get("path"),
                "sha256": shas.get(document),
                "chunks": [],
            },
        )
        chunk = hit.get("chunk_id") or hit.get("node_id")
        if chunk and chunk not in entry["chunks"]:
            entry["chunks"].append(str(chunk))
    for entry in entries.values():
        entry["chunks"].sort()
    return sorted(entries.values(), key=lambda e: e["document"])


def fingerprint(entries: list[dict[str, Any]]) -> str:
    canonical = json.dumps(
        [[e["document"], e.get("sha256"), e.get("chunks")] for e in entries],
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _document_changes(
    before: list[dict[str, Any]], after: list[dict[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    old = {e["document"]: e for e in before}
    new = {e["document"]: e for e in after}

    def brief(e: dict[str, Any]) -> dict[str, Any]:
        return {"document": e["document"], "source": e.get("source"), "path": e.get("path")}

    return {
        "added": [brief(new[d]) for d in sorted(set(new) - set(old))],
        "removed": [brief(old[d]) for d in sorted(set(old) - set(new))],
        "modified": [
            brief(new[d])
            for d in sorted(set(old) & set(new))
            if old[d].get("sha256") != new[d].get("sha256")
        ],
    }


def _due(context: ServiceContext, changed_sources: set[str] | None) -> list[dict[str, Any]]:
    from pheasant.services.artifacts import is_artifacts_source

    rows = context.state.rows(
        "SELECT DISTINCT s.id, s.kind, s.title, s.owner, s.payload_json FROM saved_artifacts s "
        "JOIN artifact_watchers w ON w.kb_id=s.kb_id AND w.artifact_id=s.id "
        "WHERE s.kb_id=? AND s.archived_at IS NULL AND w.state=? AND s.kind='question'",
        (_kb(context), ACTIVE),
    )
    due = []
    for row in rows:
        payload = json.loads(row["payload_json"] or "{}")
        watch_state = payload.get("watch") or {}
        sources = {s for s in watch_state.get("sources") or [] if not is_artifacts_source(s)}
        if (
            changed_sources is None
            or watch_state.get("dirty")
            or watch_state.get("unread")
            or not sources
            or sources & changed_sources
        ):
            due.append(
                {
                    "id": str(row["id"]),
                    "kind": row["kind"],
                    "title": row["title"],
                    "owner": row["owner"],
                    "payload": payload,
                }
            )
    return due


def _save_version(
    context: ServiceContext,
    record: dict[str, Any],
    payload: dict[str, Any],
    change: dict[str, Any] | None,
    trigger: str,
) -> None:
    from pheasant.artifacts.publications import publish

    now, change_id = _now(), _ordered_id("wc")
    with context.state.conn:
        held = context.state.rows(
            "SELECT payload_json, archived_at FROM saved_artifacts WHERE id=? AND kb_id=? "
            "FOR UPDATE",
            (record["id"], _kb(context)),
        )
        if not held or held[0]["archived_at"]:
            raise ChangedMeanwhile(f"{record['id']} was removed while it was re-checked")
        if json.loads(held[0]["payload_json"] or "{}") != record["payload"]:
            raise ChangedMeanwhile(f"{record['id']} was edited while it was re-checked")
        context.state.conn.execute(
            "UPDATE saved_artifacts SET payload_json=?, updated_at=? WHERE id=? AND kb_id=?",
            (json.dumps(payload, default=str), now, record["id"], _kb(context)),
        )
        reliance.of_saved(
            context.state,
            _kb(context),
            str(record["id"]),
            str(record["kind"]),
            record.get("owner"),
            record.get("title"),
            payload,
        )
        if change is not None:
            change_events.record(
                context.state,
                change_events.WATCH,
                str(record["id"]),
                version=str(payload["version"]),
                kb_id=_kb(context),
                payload={"change": change_id},
            )
            context.state.conn.execute(
                "INSERT INTO watch_changes(id, kb_id, artifact_id, version, trigger, "
                "payload_json, created_at) VALUES(?,?,?,?,?,?,?)",
                (
                    change_id,
                    _kb(context),
                    record["id"],
                    int(payload["version"]),
                    trigger,
                    json.dumps(change, default=str),
                    now,
                ),
            )
            publish(
                context.state,
                _kb(context),
                record["id"],
                {**record, "payload": payload},
                transaction=False,
            )


def recheck_one(
    context: ServiceContext,
    record: dict[str, Any],
    *,
    trigger: str = "sync",
    allow_answer: bool = True,
) -> str:
    payload = dict(record.get("payload") or {})
    watch_state = dict(payload.get("watch") or {})
    question = str(payload.get("question") or "").strip()
    if not question:
        return "unchanged"
    who = record.get("owner") or ANONYMOUS
    sources = list(watch_state.get("sources") or [])
    unread = watch_state.pop("unread", False)
    try:
        entries = evidence(context, question, who, sources)
    except EvidenceUnknown:
        if not unread:
            payload["watch"] = {**watch_state, "unread": True}
            _save_version(context, record, payload, None, trigger)
        return "unknown"
    stamp = fingerprint(entries)
    now = _now()
    if stamp == watch_state.get("fingerprint") and not watch_state.get("dirty"):
        if unread:
            payload["watch"] = watch_state
            _save_version(context, record, payload, None, trigger)
        return "unchanged"
    if stamp != watch_state.get("fingerprint"):
        from pheasant.services import verification

        verification.lapse(context, record, "evidence changed")
    if not allow_answer:
        watch_state["dirty"] = True
        payload["watch"] = watch_state
        _save_version(context, record, payload, None, trigger)
        return "deferred"
    result = _answer(context, question, who, sources)
    if result.get("arms_skipped"):
        payload["watch"] = {**watch_state, "dirty": True}
        _save_version(context, record, payload, None, trigger)
        return "unknown"
    fields = _answer_fields(result)
    documents = _document_changes(watch_state.get("evidence") or [], entries)
    before = str(payload.get("answer") or "")
    watch_state.update(
        {"fingerprint": stamp, "evidence": entries, "checked_at": now, "dirty": False}
    )
    if fields["answer"].strip() == before.strip():
        payload["watch"] = watch_state
        payload["citations"] = fields["citations"]
        _save_version(context, record, payload, None, trigger)
        return "same_answer"
    version = _version(record) + 1
    watch_state["changed_at"] = now
    payload.update({**fields, "version": version, "watch": watch_state})
    change = {
        "before": before[:MAX_ANSWER_CHARS],
        "after": fields["answer"],
        "documents": documents,
        "citations": fields["citations"],
    }
    _save_version(context, record, payload, change, trigger)
    try:
        from pheasant.services import artifacts

        artifacts._publish(context, {**record, "payload": payload, "archived_at": None})
    except Exception:  # noqa: BLE001 - the row is the answer; landing is best-effort
        logger.warning("could not land watched question %s", record["id"], exc_info=True)
    return "changed"


def _reread(context: ServiceContext, record: dict[str, Any]) -> dict[str, Any] | None:
    rows = context.state.rows(
        "SELECT title, owner, payload_json FROM saved_artifacts "
        "WHERE id=? AND kb_id=? AND archived_at IS NULL",
        (record["id"], _kb(context)),
    )
    if not rows:
        return None
    row = rows[0]
    return {
        **record,
        "title": row["title"],
        "owner": row["owner"],
        "payload": json.loads(row["payload_json"] or "{}"),
    }


def _recheck_once_more(
    context: ServiceContext, record: dict[str, Any], trigger: str, allow_answer: bool
) -> str:
    try:
        return recheck_one(context, record, trigger=trigger, allow_answer=allow_answer)
    except ChangedMeanwhile:
        newer = _reread(context, record)
        if newer is None:
            return "removed"
    try:
        return recheck_one(context, newer, trigger=trigger, allow_answer=allow_answer)
    except ChangedMeanwhile:
        logger.info("watched question %s was edited again; the edit is kept", record["id"])
        return "edited"


def recheck(
    context: ServiceContext,
    changed_sources: set[str] | None = None,
    *,
    trigger: str = "sync",
) -> dict[str, int]:
    tally = {"checked": 0, "unchanged": 0, "changed": 0, "same_answer": 0, "deferred": 0}
    if not enabled(context):
        return tally
    cap = int(getattr(context.config.artifacts, "watch_reanswers_per_pass", 8))
    answered = 0
    for record in _due(context, changed_sources):
        try:
            outcome = _recheck_once_more(context, record, trigger, answered < cap)
        except Exception:  # noqa: BLE001 - one question must not stop the rest
            logger.warning(
                "watched question %s could not be re-checked", record["id"], exc_info=True
            )
            continue
        tally["checked"] += 1
        tally[outcome] = tally.get(outcome, 0) + 1
        if outcome in {"changed", "same_answer", "unknown", "edited"}:
            answered += 1
    return tally


def consume(context: ServiceContext, changes: list[Any]) -> dict[str, int]:
    from pheasant.registry.kb_names import owner_of
    from pheasant.services import kb_scope
    from pheasant.services.artifacts import is_artifacts_source

    sources = {
        str(c.source_id)
        for c in changes
        if c.changed_content and c.source_id and not is_artifacts_source(c.source_id)
    }
    if not sources:
        return {"checked": 0}
    configured = context.config.knowledge_base_id
    by_kb: dict[str, set[str]] = {}
    for name in sources:
        by_kb.setdefault(owner_of(name, configured), set()).add(name)
    totals: dict[str, int] = {}
    for kb_id in sorted(by_kb):
        with kb_scope.bound_owner(context.state, kb_id):
            result = recheck(context, by_kb[kb_id])
        for key, value in result.items():
            if isinstance(value, int) and not isinstance(value, bool):
                totals[key] = totals.get(key, 0) + value
    return totals or {"checked": 0}


def runner(context: ServiceContext, *, watches: bool = True) -> Any:
    from pheasant.sync.change_feed import Runner
    from pheasant.sync.locks import SourceLease

    feed = Runner(
        context.state,
        context.config.knowledge_base_id,
        lease=SourceLease(context.state, "__watches__"),
        interval_seconds=float(getattr(context.config.artifacts, "watch_recheck_seconds", 15.0)),
    )

    def consumer(changes: list[Any]) -> None:
        consume(context, changes)

    if watches:
        feed.register(CONSUMER, consumer)
    return feed
