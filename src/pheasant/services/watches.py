"""Watched questions: answers that say when they change, and watches nobody loses quietly.

A watched question is an artifact of kind ``question`` (`services.artifacts`):
the question's text, the sources it is scoped to, its latest answer and that
answer's version. Who watches it is one row per person in
``artifact_watchers``, so there is no separate "watch" object to keep in step
with the artifact: the watch id *is* the artifact id, and any artifact (a
report, a saved thread, a composed result) can be watched the same way.

**Re-checked after a sync, answered again only when its evidence moved.** The
change feed (`sync/change_feed.py`) hands :func:`recheck` the syncs that
finished. For each question whose sources one of them touched, the evidence
fingerprint is the ordinary search, run as the question's owner (so ACLs hold
exactly as in chat), reduced to the documents and chunks it returned and each
document's sha256. No model is called for that. Only a different fingerprint
asks the question again (`services.assistant.answer`), stores the new answer
as the artifact's next version and records a ``watch_changes`` row with the
before and after answers and which cited documents were added, removed or
changed. Each watcher reads it as unread until they mark it seen.

**No watcher loses a question without being told.** Every path that deletes,
archives or retires a saved artifact calls :func:`notify_removal` inside the
transaction that removes the row (the fleet's `_defer_removal` included), so a
removal and its notices commit together. A notice copies the question and its
last answer, because it outlives the artifact. Archiving pauses the watches
instead of ending them, and restoring resumes them with a ``restored`` notice.
Losing access pauses only that person's watches (``access_lost``).

One implementation for both surfaces (rule 13): `api/watch_routes.py` and
`mcp_server/watch_tools.py` parse and call these functions.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import ArtifactNotFound, InvalidRequest

logger = logging.getLogger(__name__)

#: The change feed consumer this module registers as.
CONSUMER = "watches"
#: Who a watch belongs to when the caller is anonymous (a standalone region
#: with no sign-in): one shared person, so a watch still has a row.
ANONYMOUS = "anonymous"
#: Hits the fingerprint search keeps. Enough to notice that the evidence an
#: answer rests on moved; more makes every re-check slower for no gain.
EVIDENCE_HITS = 10
#: Before/after answers kept in one change row.
MAX_ANSWER_CHARS = 20_000

ACTIVE, PAUSED = "active", "paused"
STATES = (ACTIVE, PAUSED)

#: Removal reasons (the proposal's codes). Archiving ones pause a watch and can
#: be restored; the rest end it.
REASONS = (
    "deleted",
    "deleted_bulk",
    "archived_retention",
    "archived",
    "folder_removed",
    "readme_removed",
    "thread_deleted",
    "output_retired",
    "record_superseded",
    "source_removed",
    "access_lost",
    "restored",
)
PAUSING = frozenset({"archived", "archived_retention", "access_lost"})
RESTORABLE = frozenset({"archived", "archived_retention", "access_lost"})

#: How a notice reads, by reason.
REASON_LABELS: dict[str, str] = {
    "deleted": "Deleted",
    "deleted_bulk": "Deleted with others",
    "archived_retention": "Archived by retention",
    "archived": "Archived",
    "folder_removed": "Removed with its folder",
    "readme_removed": "Removed from the taxonomy",
    "thread_deleted": "Thread deleted",
    "output_retired": "Composed result retired",
    "record_superseded": "Record retired",
    "source_removed": "Source removed",
    "access_lost": "Paused: you no longer have access",
    "restored": "Restored",
}


@dataclass(frozen=True)
class _Removal:
    reason: str
    actor: str | None
    batch_id: str | None


_REMOVING: ContextVar[_Removal | None] = ContextVar("pheasant_watch_removal", default=None)


@contextmanager
def removing(reason: str, actor: str | None = None, *, batch: bool = False) -> Iterator[None]:
    """Say why the removals inside happen; the outermost reason wins.

    `artifact_lifecycle.delete_many` deletes each artifact through
    `artifacts.delete`, and a folder removal reaches `artifacts.forget_removed`
    through `archive.archive_documents`: the path the person took is the
    reason a watcher should read, not the helper it went through.
    """

    if _REMOVING.get() is not None:
        yield
        return
    token = _REMOVING.set(
        _Removal(reason, actor, f"batch-{secrets.token_hex(6)}" if batch else None)
    )
    try:
        yield
    finally:
        _REMOVING.reset(token)


def _ordered_id(prefix: str) -> str:
    """An id in write order, so two rows written in one second still sort."""

    return f"{prefix}-{time.time_ns():020d}{secrets.token_hex(6)}"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _who(principal: str | None) -> str:
    from pheasant.services.artifacts import owner

    return owner(principal) or ANONYMOUS


def _kb(context: ServiceContext) -> str:
    return context.config.knowledge_base_id


def enabled(context: ServiceContext) -> bool:
    return bool(getattr(context.config.artifacts, "watches_enabled", True))


def _require_enabled(context: ServiceContext) -> None:
    if not enabled(context):
        raise InvalidRequest(
            "watched questions are turned off in this region (artifacts.watches_enabled)"
        )


def _in(values: list[str]) -> str:
    return ",".join("?" for _ in values)


# --------------------------------------------------------------------------
# Evidence: what an answer rests on, without asking a model


def _sources_of(citations: list[dict[str, Any]] | None) -> list[str]:
    from pheasant.services.artifacts import ARTIFACTS_SOURCE

    seen: list[str] = []
    for citation in citations or []:
        source = citation.get("source_id") or citation.get("source")
        if source and source != ARTIFACTS_SOURCE and source not in seen:
            seen.append(str(source))
    return seen


def evidence(
    context: ServiceContext, question: str, principal: str | None, sources: list[str]
) -> list[dict[str, Any]]:
    """The documents the question's search returns now, with each one's sha256."""

    from pheasant.services import retrieval

    found = retrieval.search(
        context,
        retrieval.SearchRequest(
            query=question,
            max_results=EVIDENCE_HITS,
            principal=None if principal == ANONYMOUS else principal,
            artifacts="exclude",
            source_names=list(sources) or None,
        ),
    )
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


# --------------------------------------------------------------------------
# Watching


@dataclass(frozen=True)
class WatchRequest:
    """Watch a question (made into a question artifact) or an existing artifact."""

    question: str | None = None
    artifact_id: str | None = None
    #: An answer the caller already has (the Notebook's ``answer_id``): kept as
    #: the question's first version rather than asked again.
    answer_id: str | None = None
    principal: str | None = None
    #: The sources the question is re-checked against; empty means the sources
    #: its answer cited, and if it cited none, every source.
    sources: list[str] = field(default_factory=list)
    title: str | None = None
    conversation_id: str | None = None
    channel: str | None = None
    #: An answer payload already in hand (the chat's ``@watch``): kept as the
    #: first version rather than asked again. Not exposed on either transport.
    answer: dict[str, Any] | None = None


def _normalized(question: str) -> str:
    return " ".join(question.split()).strip().lower()


def _answer(context: ServiceContext, question: str, principal: str | None, sources: list[str]):
    from pheasant.services import assistant
    from pheasant.telemetry import usage as metering

    with metering.channel("watches"):
        return assistant.answer(
            context,
            assistant.AnswerRequest(
                question=question,
                principal=None if principal == ANONYMOUS else principal,
                artifacts="exclude",
                source_names=list(sources) or None,
                save=False,
                visual="none",
                channel="internal",
            ),
        )


def _answer_fields(result: dict[str, Any]) -> dict[str, Any]:
    from pheasant.assistant.artifact_files import artifact_payload

    compact = artifact_payload({**result, "answer_mode": None})
    return {
        "answer": str(result.get("answer") or "")[:MAX_ANSWER_CHARS],
        "citations": compact.get("citations") or [],
        "files": compact.get("files") or [],
    }


def _existing_question(
    context: ServiceContext, question: str, sources: list[str], principal: str | None
) -> dict[str, Any] | None:
    """A live question artifact asking the same thing, so watchers share one."""

    from pheasant.services import artifacts

    wanted = _normalized(question)
    for row in context.state.rows(
        "SELECT id FROM saved_artifacts WHERE kb_id=? AND kind='question' "
        "AND archived_at IS NULL ORDER BY created_at",
        (_kb(context),),
    ):
        try:
            record = artifacts._load(context, str(row["id"]), principal)
        except ArtifactNotFound:
            continue
        payload = record.get("payload") or {}
        watch = payload.get("watch") or {}
        if _normalized(str(payload.get("question") or "")) != wanted:
            continue
        if sources and sorted(watch.get("sources") or []) != sorted(sources):
            continue
        return record
    return None


def _create_question(context: ServiceContext, request: WatchRequest, who: str) -> dict[str, Any]:
    from pheasant.services import artifacts
    from pheasant.services.artifact_trace import channel_of

    question = str(request.question or "").strip()
    result: dict[str, Any] | None = request.answer
    if result is None and request.answer_id:
        from pheasant.services import answer_resume
        from pheasant.services.artifacts import owner

        kept = answer_resume.read(context, request.answer_id, owner(request.principal))
        result = kept.get("answer") or None
        if result and not question:
            question = str(result.get("question") or "").strip()
    if not question:
        raise InvalidRequest("watch_question needs a question, an answer_id or an artifact_id")
    sources = list(request.sources or [])
    if result is None:
        result = _answer(context, question, who, sources)
    fields = _answer_fields(result)
    sources = sources or _sources_of(fields["citations"])
    entries = evidence(context, question, who, sources)
    now = _now()
    payload = {
        "question": question,
        **fields,
        "version": 1,
        "watch": {
            "sources": sources,
            "fingerprint": fingerprint(entries),
            "evidence": entries,
            "checked_at": now,
            "changed_at": now,
            "dirty": False,
        },
    }
    return artifacts._store(
        context,
        "question",
        str(request.title or question)[:120],
        payload,
        None if who == ANONYMOUS else who,
        conversation_id=request.conversation_id,
        channel=channel_of(request.channel),
        permission="knowledge.use",
    )


def _version(record: dict[str, Any]) -> int:
    return int((record.get("payload") or {}).get("version") or 1)


def _add_watcher(context: ServiceContext, artifact_id: str, who: str, version: int) -> bool:
    now = _now()
    rows = context.state.rows(
        "SELECT state FROM artifact_watchers WHERE kb_id=? AND artifact_id=? AND principal=?",
        (_kb(context), artifact_id, who),
    )
    if rows:
        if rows[0]["state"] != ACTIVE:
            context.state.execute(
                "UPDATE artifact_watchers SET state=?, pause_reason=NULL, updated_at=? "
                "WHERE kb_id=? AND artifact_id=? AND principal=?",
                (ACTIVE, now, _kb(context), artifact_id, who),
            )
        return False
    context.state.execute(
        "INSERT INTO artifact_watchers(kb_id, artifact_id, principal, state, pause_reason, "
        "last_seen_version, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?) "
        "ON CONFLICT(kb_id, artifact_id, principal) DO NOTHING",
        (_kb(context), artifact_id, who, ACTIVE, None, version, now, now),
    )
    return True


def watch(context: ServiceContext, request: WatchRequest) -> dict[str, Any]:
    """Watch a question or an artifact; the watch. Watching twice is one watch."""

    require_permission("knowledge.use")
    _require_enabled(context)
    from pheasant.services import artifacts

    who = _who(request.principal)
    if request.artifact_id:
        record = artifacts._load(context, request.artifact_id, request.principal)
        if record.get("archived_at"):
            raise InvalidRequest("that artifact is archived; restore it before watching it")
        created = False
    else:
        question = str(request.question or "").strip()
        record = (
            _existing_question(context, question, list(request.sources or []), request.principal)
            if question
            else None
        )
        created = record is None
        if record is None:
            record = _create_question(context, request, who)
    added = _add_watcher(context, str(record["id"]), who, _version(record))
    view = get_watch(context, str(record["id"]), request.principal)
    return {**view, "created_question": created, "already_watching": not added}


def _watch_row(context: ServiceContext, artifact_id: str, who: str) -> dict[str, Any] | None:
    rows = context.state.rows(
        "SELECT artifact_id, principal, state, pause_reason, last_seen_version, created_at "
        "FROM artifact_watchers WHERE kb_id=? AND artifact_id=? AND principal=?",
        (_kb(context), artifact_id, who),
    )
    return dict(rows[0]) if rows else None


def _watcher_counts(context: ServiceContext, artifact_ids: list[str]) -> dict[str, int]:
    if not artifact_ids:
        return {}
    return {
        str(r["artifact_id"]): int(r["n"])
        for r in context.state.rows(
            "SELECT artifact_id, COUNT(*) AS n FROM artifact_watchers WHERE kb_id=? "
            f"AND artifact_id IN ({_in(artifact_ids)}) GROUP BY artifact_id",
            (_kb(context), *artifact_ids),
        )
    }


def watcher_count(
    context: ServiceContext, artifact_ids: list[str], *, excluding: str | None = None
) -> int:
    """How many watches end or pause if these go: a delete's confirm says it."""

    if not artifact_ids:
        return 0
    params: list[Any] = [_kb(context), *artifact_ids]
    clause = ""
    if excluding:
        clause = " AND principal <> ?"
        params.append(excluding)
    rows = context.state.rows(
        "SELECT COUNT(*) AS n FROM artifact_watchers WHERE kb_id=? "
        f"AND artifact_id IN ({_in(artifact_ids)}){clause}",
        tuple(params),
    )
    return int(rows[0]["n"]) if rows else 0


def _view(
    record: dict[str, Any], row: dict[str, Any], watchers: int, summary: dict[str, Any] | None
) -> dict[str, Any]:
    payload = record.get("payload") or {}
    watch_state = payload.get("watch") or {}
    version = _version(record)
    seen = int(row.get("last_seen_version") or 0)
    return {
        "id": record["id"],
        "artifact_id": record["id"],
        "kind": record["kind"],
        "title": record["title"],
        "question": payload.get("question"),
        "owner": record.get("owner"),
        "state": row["state"],
        "pause_reason": row.get("pause_reason"),
        "version": version,
        "last_seen_version": seen,
        "unread": max(0, version - seen) if row["state"] == ACTIVE else 0,
        "rechecked": record["kind"] == "question" or bool(payload.get("question")),
        "sources": watch_state.get("sources") or [],
        "checked_at": watch_state.get("checked_at"),
        "changed_at": watch_state.get("changed_at"),
        "watchers": watchers,
        "watching_since": row.get("created_at"),
        "archived": bool(record.get("archived_at")),
        **({"latest": summary} if summary is not None else {}),
    }


def get_watch(context: ServiceContext, watch_id: str, principal: str | None) -> dict[str, Any]:
    """One of the caller's watches, with its latest answer."""

    require_permission("knowledge.use")
    from pheasant.services import artifacts

    who = _who(principal)
    row = _watch_row(context, watch_id, who)
    if row is None:
        raise ArtifactNotFound(watch_id)
    record = artifacts._load(context, watch_id, principal)
    payload = record.get("payload") or {}
    latest = {
        "answer": payload.get("answer"),
        "citations": payload.get("citations") or [],
    }
    counts = _watcher_counts(context, [watch_id])
    return _view(record, row, counts.get(watch_id, 0), latest)


def list_watches(
    context: ServiceContext, principal: str | None, *, state: str | None = None, limit: int = 200
) -> dict[str, Any]:
    """The caller's watches, newest change first, with unread counts."""

    require_permission("knowledge.use")
    from pheasant.services import artifacts

    if state is not None and state not in STATES:
        raise InvalidRequest(f"state must be one of {', '.join(STATES)}")
    who = _who(principal)
    params: list[Any] = [_kb(context), who]
    clause = ""
    if state:
        clause = " AND state=?"
        params.append(state)
    rows = [
        dict(r)
        for r in context.state.rows(
            "SELECT artifact_id, principal, state, pause_reason, last_seen_version, created_at "
            f"FROM artifact_watchers WHERE kb_id=? AND principal=?{clause}",
            tuple(params),
        )
    ]
    counts = _watcher_counts(context, [str(r["artifact_id"]) for r in rows])
    watches = []
    for row in rows:
        try:
            record = artifacts._load(context, str(row["artifact_id"]), principal)
        except ArtifactNotFound:
            continue
        watches.append(_view(record, row, counts.get(str(row["artifact_id"]), 0), None))
    watches.sort(key=lambda w: w.get("changed_at") or w.get("watching_since") or "", reverse=True)
    watches = watches[: max(1, min(int(limit), 1000))]
    return {
        "watches": watches,
        "unread": sum(1 for w in watches if w["unread"]),
        "unread_notices": _unread_notices(context, who),
        "enabled": enabled(context),
    }


@dataclass(frozen=True)
class WatchUpdate:
    state: str | None = None
    #: Mark every change so far as read.
    seen: bool = False


def update_watch(
    context: ServiceContext, watch_id: str, principal: str | None, update: WatchUpdate
) -> dict[str, Any]:
    """Pause, resume or mark seen one of the caller's watches."""

    require_permission("knowledge.use")
    from pheasant.services import artifacts

    if update.state is not None and update.state not in STATES:
        raise InvalidRequest(f"state must be one of {', '.join(STATES)}")
    who = _who(principal)
    row = _watch_row(context, watch_id, who)
    if row is None:
        raise ArtifactNotFound(watch_id)
    record = artifacts._load(context, watch_id, principal)
    now = _now()
    if update.state is not None and update.state != row["state"]:
        if update.state == ACTIVE and record.get("archived_at"):
            raise InvalidRequest("that artifact is archived; its watch resumes when it is restored")
        context.state.execute(
            "UPDATE artifact_watchers SET state=?, pause_reason=?, updated_at=? "
            "WHERE kb_id=? AND artifact_id=? AND principal=?",
            (
                update.state,
                "paused" if update.state == PAUSED else None,
                now,
                _kb(context),
                watch_id,
                who,
            ),
        )
    if update.seen:
        context.state.execute(
            "UPDATE artifact_watchers SET last_seen_version=?, updated_at=? "
            "WHERE kb_id=? AND artifact_id=? AND principal=?",
            (_version(record), now, _kb(context), watch_id, who),
        )
    return get_watch(context, watch_id, principal)


def unwatch(context: ServiceContext, target: str, principal: str | None) -> dict[str, Any]:
    """End the caller's own watch (or ``all`` of them). Idempotent.

    Only the caller's row goes: the artifact, its versions and everybody
    else's watches stay. A second call answers ``not watching``, never a 404.
    """

    require_permission("knowledge.use")
    who = _who(principal)
    target = str(target or "").strip()
    if not target:
        raise InvalidRequest("unwatch needs a watch id, an artifact id or 'all'")
    if target == "all":
        rows = context.state.rows(
            "SELECT artifact_id FROM artifact_watchers WHERE kb_id=? AND principal=?",
            (_kb(context), who),
        )
        ids = [str(r["artifact_id"]) for r in rows]
        context.state.execute(
            "DELETE FROM artifact_watchers WHERE kb_id=? AND principal=?", (_kb(context), who)
        )
        return {
            "status": "unwatched" if ids else "not watching",
            "unwatched": ids,
        }
    exists = _watch_row(context, target, who)
    if exists is None:
        return {"status": "not watching", "unwatched": []}
    context.state.execute(
        "DELETE FROM artifact_watchers WHERE kb_id=? AND artifact_id=? AND principal=?",
        (_kb(context), target, who),
    )
    return {"status": "unwatched", "unwatched": [target]}


def unwatch_words(context: ServiceContext, words: str, principal: str | None) -> dict[str, Any]:
    """``@unwatch``'s reading of a name: ``all``, a watch id, or the question.

    A question is matched against the caller's own watched questions by its
    normalized text, so ``@unwatch how long do refunds take`` ends the watch
    ``@watch how long do refunds take`` started, and nobody else's.
    """

    require_permission("knowledge.use")
    from pheasant.services import artifacts

    who = _who(principal)
    wanted = str(words or "").strip()
    if wanted.lower() == "all":
        return unwatch(context, "all", principal)
    if _watch_row(context, wanted, who) is not None:
        return unwatch(context, wanted, principal)
    normal = _normalized(wanted)
    ended: list[str] = []
    for row in context.state.rows(
        "SELECT artifact_id FROM artifact_watchers WHERE kb_id=? AND principal=?",
        (_kb(context), who),
    ):
        artifact_id = str(row["artifact_id"])
        try:
            record = artifacts._load(context, artifact_id, principal)
        except ArtifactNotFound:
            continue
        payload = record.get("payload") or {}
        asked = _normalized(str(payload.get("question") or record.get("title") or ""))
        if asked == normal:
            ended.extend(unwatch(context, artifact_id, principal)["unwatched"])
    return {"status": "unwatched" if ended else "not watching", "unwatched": ended}


def list_changes(
    context: ServiceContext, watch_id: str, principal: str | None, *, limit: int = 20
) -> dict[str, Any]:
    """How a watched question's answer changed, newest first."""

    require_permission("knowledge.use")
    from pheasant.services import artifacts

    who = _who(principal)
    row = _watch_row(context, watch_id, who)
    if row is None:
        raise ArtifactNotFound(watch_id)
    record = artifacts._load(context, watch_id, principal)
    rows = context.state.rows(
        "SELECT id, version, trigger, payload_json, created_at FROM watch_changes "
        "WHERE kb_id=? AND artifact_id=? ORDER BY version DESC LIMIT ?",
        (_kb(context), watch_id, max(1, min(int(limit), 200))),
    )
    seen = int(row.get("last_seen_version") or 0)
    changes = []
    for change in rows:
        body = json.loads(change["payload_json"] or "{}")
        changes.append(
            {
                "id": change["id"],
                "version": int(change["version"]),
                "trigger": change["trigger"],
                "created_at": change["created_at"],
                "unread": int(change["version"]) > seen,
                **body,
            }
        )
    return {
        "watch": watch_id,
        "title": record["title"],
        "question": (record.get("payload") or {}).get("question"),
        "version": _version(record),
        "changes": changes,
    }


# --------------------------------------------------------------------------
# Notices


def _unread_notices(context: ServiceContext, who: str) -> int:
    rows = context.state.rows(
        "SELECT COUNT(*) AS n FROM watch_notices WHERE kb_id=? AND principal=? AND read_at IS NULL",
        (_kb(context), who),
    )
    return int(rows[0]["n"]) if rows else 0


def list_notices(
    context: ServiceContext,
    principal: str | None,
    *,
    unread_only: bool = False,
    limit: int = 50,
) -> dict[str, Any]:
    """What happened to questions the caller watched: removed, archived, restored."""

    require_permission("knowledge.use")
    who = _who(principal)
    clause = " AND read_at IS NULL" if unread_only else ""
    rows = context.state.rows(
        "SELECT id, artifact_id, question, title, reason, actor, batch_id, last_answer, "
        "restorable, created_at, read_at FROM watch_notices "
        f"WHERE kb_id=? AND principal=?{clause} ORDER BY created_at DESC, id DESC LIMIT ?",
        (_kb(context), who, max(1, min(int(limit), 500))),
    )
    notices = []
    for row in rows:
        reason = str(row["reason"])
        notices.append(
            {
                "id": row["id"],
                "artifact_id": row["artifact_id"],
                "question": row["question"],
                "title": row["title"],
                "reason": reason,
                "label": REASON_LABELS.get(reason, reason),
                "actor": row["actor"],
                "batch_id": row["batch_id"],
                "last_answer": row["last_answer"],
                "restorable": bool(row["restorable"]),
                "created_at": row["created_at"],
                "read": row["read_at"] is not None,
            }
        )
    return {"notices": notices, "unread": _unread_notices(context, who)}


def mark_notices_read(
    context: ServiceContext, principal: str | None, ids: list[str] | None = None
) -> dict[str, Any]:
    require_permission("knowledge.use")
    who = _who(principal)
    params: list[Any] = [_now(), _kb(context), who]
    clause = ""
    if ids:
        clause = f" AND id IN ({_in(list(ids))})"
        params.extend(ids)
    context.state.execute(
        f"UPDATE watch_notices SET read_at=? WHERE kb_id=? AND principal=? AND read_at IS NULL"
        f"{clause}",
        tuple(params),
    )
    return {"unread": _unread_notices(context, who)}


def _records(context: ServiceContext, ids: list[str]) -> dict[str, dict[str, Any]]:
    if not ids:
        return {}
    out = {}
    for row in context.state.rows(
        "SELECT id, kind, title, payload_json FROM saved_artifacts WHERE kb_id=? "
        f"AND id IN ({_in(ids)})",
        (_kb(context), *ids),
    ):
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except ValueError:
            payload = {}
        out[str(row["id"])] = {"kind": row["kind"], "title": row["title"], "payload": payload}
    return out


def notify_removal(
    context: ServiceContext,
    artifact_ids: list[str],
    reason: str | None = None,
    actor: str | None = None,
    *,
    records: dict[str, dict[str, Any]] | None = None,
    transaction: bool = False,
) -> int:
    """Tell every other watcher that these artifacts are going; the notices written.

    Called *inside* the transaction that removes the rows (``transaction`` is
    for a caller that holds none), so the removal and its notices commit
    together or not at all. The reason and actor of an enclosing
    :func:`removing` win over what the helper passed. Deleting ends the
    watches; archiving and losing access pause them.
    """

    ids = [str(i) for i in artifact_ids if i]
    if not ids:
        return 0
    state = context.state
    rows = [
        dict(r)
        for r in state.rows(
            "SELECT artifact_id, principal, state FROM artifact_watchers WHERE kb_id=? "
            f"AND artifact_id IN ({_in(ids)})",
            (_kb(context), *ids),
        )
    ]
    if not rows:
        return 0
    outer = _REMOVING.get()
    if outer is not None:
        reason, actor, batch = outer.reason, outer.actor or actor, outer.batch_id
    else:
        batch = None
    reason = reason or "deleted"
    known = records if records is not None else _records(context, ids)
    now = _now()
    notices = []
    for row in rows:
        artifact_id = str(row["artifact_id"])
        record = known.get(artifact_id) or {}
        payload = record.get("payload") or {}
        this_reason = reason
        if this_reason == "deleted" and record.get("kind") == "thread":
            this_reason = "thread_deleted"
        if row["principal"] == actor and this_reason not in {"access_lost"}:
            continue
        notices.append(
            (
                _ordered_id("wn"),
                _kb(context),
                row["principal"],
                artifact_id,
                str(payload.get("question") or "")[:2000] or None,
                record.get("title"),
                this_reason,
                actor,
                batch,
                str(payload.get("answer") or "")[:MAX_ANSWER_CHARS] or None,
                1 if this_reason in RESTORABLE else 0,
                now,
            )
        )

    def write() -> None:
        if notices:
            state.conn.executemany(
                "INSERT INTO watch_notices(id, kb_id, principal, artifact_id, question, title, "
                "reason, actor, batch_id, last_answer, restorable, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                notices,
            )
        if reason in PAUSING:
            state.conn.execute(
                "UPDATE artifact_watchers SET state=?, pause_reason=?, updated_at=? "
                f"WHERE kb_id=? AND artifact_id IN ({_in(ids)})",
                (PAUSED, reason, now, _kb(context), *ids),
            )
        else:
            state.conn.execute(
                f"DELETE FROM artifact_watchers WHERE kb_id=? AND artifact_id IN ({_in(ids)})",
                (_kb(context), *ids),
            )

    if transaction:
        with state.conn:
            write()
    else:
        write()
    return len(notices)


def notify_restored(
    context: ServiceContext, artifact_ids: list[str], actor: str | None = None
) -> int:
    """Resume the watches an archive paused, and tell the same people."""

    ids = [str(i) for i in artifact_ids if i]
    if not ids:
        return 0
    paused = [
        dict(r)
        for r in context.state.rows(
            "SELECT artifact_id, principal FROM artifact_watchers WHERE kb_id=? AND state=? "
            "AND pause_reason IN ('archived','archived_retention') "
            f"AND artifact_id IN ({_in(ids)})",
            (_kb(context), PAUSED, *ids),
        )
    ]
    if not paused:
        return 0
    known = _records(context, ids)
    now = _now()
    notices = [
        (
            _ordered_id("wn"),
            _kb(context),
            row["principal"],
            str(row["artifact_id"]),
            str((known.get(str(row["artifact_id"])) or {}).get("payload", {}).get("question") or "")
            or None,
            (known.get(str(row["artifact_id"])) or {}).get("title"),
            "restored",
            actor,
            None,
            None,
            0,
            now,
        )
        for row in paused
        if row["principal"] != actor
    ]
    with context.state.conn:
        if notices:
            context.state.conn.executemany(
                "INSERT INTO watch_notices(id, kb_id, principal, artifact_id, question, title, "
                "reason, actor, batch_id, last_answer, restorable, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                notices,
            )
        context.state.conn.execute(
            "UPDATE artifact_watchers SET state=?, pause_reason=NULL, updated_at=? "
            "WHERE kb_id=? AND state=? AND pause_reason IN ('archived','archived_retention') "
            f"AND artifact_id IN ({_in(ids)})",
            (ACTIVE, now, _kb(context), PAUSED, *ids),
        )
    return len(notices)


def pause_principal(context: ServiceContext, principal: str, reason: str = "access_lost") -> int:
    """Pause everything one person watches (they lost access); tell only them."""

    rows = context.state.rows(
        "SELECT artifact_id FROM artifact_watchers WHERE kb_id=? AND principal=? AND state=?",
        (_kb(context), principal, ACTIVE),
    )
    ids = [str(r["artifact_id"]) for r in rows]
    if not ids:
        return 0
    known = _records(context, ids)
    now = _now()
    with context.state.conn:
        context.state.conn.executemany(
            "INSERT INTO watch_notices(id, kb_id, principal, artifact_id, question, title, "
            "reason, actor, batch_id, last_answer, restorable, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    _ordered_id("wn"),
                    _kb(context),
                    principal,
                    artifact_id,
                    None,  # nothing about the content: they can no longer read it
                    (known.get(artifact_id) or {}).get("title"),
                    reason,
                    None,
                    None,
                    None,
                    1,
                    now,
                )
                for artifact_id in ids
            ],
        )
        context.state.conn.execute(
            "UPDATE artifact_watchers SET state=?, pause_reason=?, updated_at=? "
            "WHERE kb_id=? AND principal=? AND state=?",
            (PAUSED, reason, now, _kb(context), principal, ACTIVE),
        )
    return len(ids)


def resume_principal(context: ServiceContext, principal: str) -> int:
    """Access came back: the watches it paused resume."""

    rows = context.state.rows(
        "SELECT COUNT(*) AS n FROM artifact_watchers WHERE kb_id=? AND principal=? "
        "AND pause_reason='access_lost'",
        (_kb(context), principal),
    )
    count = int(rows[0]["n"]) if rows else 0
    if count:
        context.state.execute(
            "UPDATE artifact_watchers SET state=?, pause_reason=NULL, updated_at=? "
            "WHERE kb_id=? AND principal=? AND pause_reason='access_lost'",
            (ACTIVE, _now(), _kb(context), principal),
        )
    return count


# --------------------------------------------------------------------------
# Re-checking after a sync


def _due(context: ServiceContext, changed_sources: set[str] | None) -> list[dict[str, Any]]:
    """Live, watched artifacts that ask a question and a change may have moved."""

    from pheasant.services.artifacts import ARTIFACTS_SOURCE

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
        sources = set(watch_state.get("sources") or []) - {ARTIFACTS_SOURCE}
        if (
            changed_sources is None
            or watch_state.get("dirty")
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
    """The artifact's next payload, its publication version and its change row, together."""

    from pheasant.artifacts.publications import publish

    now = _now()
    with context.state.conn:
        context.state.conn.execute(
            "UPDATE saved_artifacts SET payload_json=?, updated_at=? WHERE id=? AND kb_id=?",
            (json.dumps(payload, default=str), now, record["id"], _kb(context)),
        )
        if change is not None:
            context.state.conn.execute(
                "INSERT INTO watch_changes(id, kb_id, artifact_id, version, trigger, "
                "payload_json, created_at) VALUES(?,?,?,?,?,?,?)",
                (
                    _ordered_id("wc"),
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
    """``unchanged``, ``changed``, ``deferred`` or ``same_answer`` for one question."""

    payload = dict(record.get("payload") or {})
    watch_state = dict(payload.get("watch") or {})
    question = str(payload.get("question") or "").strip()
    if not question:
        return "unchanged"
    who = record.get("owner") or ANONYMOUS
    sources = list(watch_state.get("sources") or [])
    entries = evidence(context, question, who, sources)
    stamp = fingerprint(entries)
    now = _now()
    if stamp == watch_state.get("fingerprint") and not watch_state.get("dirty"):
        return "unchanged"
    if not allow_answer:
        watch_state["dirty"] = True
        payload["watch"] = watch_state
        _save_version(context, record, payload, None, trigger)
        return "deferred"
    result = _answer(context, question, who, sources)
    fields = _answer_fields(result)
    documents = _document_changes(watch_state.get("evidence") or [], entries)
    before = str(payload.get("answer") or "")
    watch_state.update(
        {"fingerprint": stamp, "evidence": entries, "checked_at": now, "dirty": False}
    )
    if fields["answer"].strip() == before.strip():
        # The evidence moved and the answer did not: nobody is told, and the
        # stored fingerprint follows the evidence so it is not asked again.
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


def recheck(
    context: ServiceContext,
    changed_sources: set[str] | None = None,
    *,
    trigger: str = "sync",
) -> dict[str, int]:
    """One pass: each due question checked once, at most the cap answered again."""

    tally = {"checked": 0, "unchanged": 0, "changed": 0, "same_answer": 0, "deferred": 0}
    if not enabled(context):
        return tally
    cap = int(getattr(context.config.artifacts, "watch_reanswers_per_pass", 8))
    answered = 0
    for record in _due(context, changed_sources):
        try:
            outcome = recheck_one(context, record, trigger=trigger, allow_answer=answered < cap)
        except Exception:  # noqa: BLE001 - one question must not stop the rest
            logger.warning(
                "watched question %s could not be re-checked", record["id"], exc_info=True
            )
            continue
        tally["checked"] += 1
        tally[outcome] = tally.get(outcome, 0) + 1
        if outcome in {"changed", "same_answer"}:
            answered += 1
    return tally


def consume(context: ServiceContext, changes: list[Any]) -> dict[str, int]:
    """The change feed's consumer: syncs that changed content, outside ``artifacts``."""

    from pheasant.services.artifacts import ARTIFACTS_SOURCE

    sources = {
        str(c.source_id)
        for c in changes
        if c.changed_content and c.source_id and c.source_id != ARTIFACTS_SOURCE
    }
    if not sources:
        return {"checked": 0}
    return recheck(context, sources)


def prune_notices(context: ServiceContext, *, now: datetime | None = None) -> None:
    days = int(getattr(context.config.artifacts, "job_retention_days", 30) or 30)
    cutoff = ((now or datetime.now(UTC)) - timedelta(days=days)).isoformat(timespec="seconds")
    context.state.execute(
        "DELETE FROM watch_notices WHERE kb_id=? AND created_at < ?", (_kb(context), cutoff)
    )


def runner(context: ServiceContext) -> Any:
    """A change-feed runner with this module's consumer, for a serving process."""

    from pheasant.sync.change_feed import Runner
    from pheasant.sync.locks import SourceLease

    feed = Runner(
        context.state,
        _kb(context),
        lease=SourceLease(context.state, "__watches__"),
        interval_seconds=float(getattr(context.config.artifacts, "watch_recheck_seconds", 15.0)),
    )

    def consumer(changes: list[Any]) -> None:
        consume(context, changes)
        prune_notices(context)

    feed.register(CONSUMER, consumer)
    return feed
