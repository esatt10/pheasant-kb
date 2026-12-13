"""Watched questions: answers that say when they change, and watches nobody loses quietly.

A watched question is an artifact of kind ``question`` (`services.artifacts`):
the question's text, the sources it is scoped to, its latest answer and that
answer's version. Who watches it is one row per person in
``artifact_watchers``, so there is no separate "watch" object to keep in step
with the artifact: the watch id *is* the artifact id, and any artifact (a
report, a saved thread, a composed result) can be watched the same way.

**Re-checked after a sync, answered again only when its evidence moved.** The
change feed (`sync/change_feed.py`) hands `services.watch_recheck.recheck` the syncs that
finished. For each question whose sources one of them touched, the evidence
fingerprint is the ordinary search, run as the question's owner (so ACLs hold
exactly as in chat), reduced to the documents and chunks it returned and each
document's sha256. No model is called for that. Only a different fingerprint
asks the question again (`services.assistant.answer`), stores the new answer
as the artifact's next version and records a ``watch_changes`` row with the
before and after answers and which cited documents were added, removed or
changed. Each watcher reads it as unread until they mark it seen.

**No watcher loses a question without being told.** Every path that deletes,
archives or retires a saved artifact calls `services.watch_notices.notify_removal` inside the
transaction that removes the row (the fleet's `_defer_removal` included), so a
removal and its notices commit together. A notice copies the question and its
last answer, because it outlives the artifact. Archiving pauses the watches
instead of ending them, and restoring resumes them with a ``restored`` notice.
Losing access pauses only that person's watches (``access_lost``).

This module owns the watches; re-checking is `services/watch_recheck.py` and
notices `services/watch_notices.py`. One implementation for both surfaces
(rule 13): `api/watch_routes.py` and `mcp_server/watch_tools.py` parse and call
these functions.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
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


def _ordered_id(prefix: str) -> str:
    """An id in write order, so two rows written in one second still sort."""

    return f"{prefix}-{time.time_ns():020d}{secrets.token_hex(6)}"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _who(principal: str | None) -> str:
    from pheasant.services.artifacts import owner

    return owner(principal) or ANONYMOUS


def _kb(context: ServiceContext) -> str:
    """The bound knowledge base: a watch is listed where it was made."""

    return context.knowledge_base()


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
                # Re-asked because the evidence moved; never served a kept answer.
                reuse="off",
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
    from pheasant.services.watch_recheck import _sources_of, evidence, fingerprint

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
    from pheasant.services import artifacts, verification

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
    view = _view(record, row, counts.get(watch_id, 0), latest)
    view["verification"] = verification.blocks(context.state, [watch_id]).get(watch_id)
    return view


def list_watches(
    context: ServiceContext, principal: str | None, *, state: str | None = None, limit: int = 200
) -> dict[str, Any]:
    """The caller's watches, newest change first, with unread counts."""

    require_permission("knowledge.use")
    from pheasant.services import artifacts, verification, watch_notices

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
    vouched = verification.blocks(context.state, [w["id"] for w in watches])
    for entry in watches:
        entry["verification"] = vouched.get(entry["id"])
    return {
        "watches": watches,
        "unread": sum(1 for w in watches if w["unread"]),
        "unread_notices": watch_notices.unread(context, who),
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
