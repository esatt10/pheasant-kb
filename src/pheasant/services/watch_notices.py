from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import change_events, run_store, workspace_scope
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.watches import (
    ACTIVE,
    MAX_ANSWER_CHARS,
    PAUSED,
    _in,
    _kb,
    _now,
    _ordered_id,
    _who,
)

logger = logging.getLogger(__name__)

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
    "verification_lapsed",
    "trigger_paused",
    "budget_most",
    "workspace_agent_asks",
    "nobody_answers",
)
PAUSING = frozenset({"archived", "archived_retention", "access_lost"})
RESTORABLE = frozenset({"archived", "archived_retention", "access_lost"})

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
    "verification_lapsed": "Verification needs a re-check: its sources changed",
    "trigger_paused": "Paused after three failures in a row",
    "budget_most": "Most of the agent's spending limit is used",
    "workspace_agent_asks": "The Workspace agent waits for an Admin's yes",
    "nobody_answers": "A workspace schedule lost its Admin or key; save it again to keep it",
}


@dataclass(frozen=True)
class _Removal:
    reason: str
    actor: str | None
    batch_id: str | None


_REMOVING: ContextVar[_Removal | None] = ContextVar("pheasant_watch_removal", default=None)


@contextmanager
def removing(reason: str, actor: str | None = None, *, batch: bool = False) -> Iterator[None]:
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


def unread(context: ServiceContext, who: str) -> int:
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
    return {"notices": notices, "unread": unread(context, who)}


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
    return {"unread": unread(context, who)}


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
            change_events.noticed(state, notices)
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
            change_events.noticed(context.state, notices)
        context.state.conn.execute(
            "UPDATE artifact_watchers SET state=?, pause_reason=NULL, updated_at=? "
            "WHERE kb_id=? AND state=? AND pause_reason IN ('archived','archived_retention') "
            f"AND artifact_id IN ({_in(ids)})",
            (ACTIVE, now, _kb(context), PAUSED, *ids),
        )
    return len(notices)


def about_agents(
    context: ServiceContext, principal: str, subject: str, reason: str, *, once: bool = False
) -> bool:
    state = context.state
    now = _now()
    with state.conn:
        if once:
            fresh = state.rows(
                "INSERT INTO run_keys(job_key, created_at) VALUES(?,?) "
                "ON CONFLICT(job_key) DO NOTHING RETURNING job_key",
                (f"notice:{reason}:{subject}:{principal}", now),
            )
            if not fresh:
                return False
        notice = (_ordered_id("wn"), _kb(context), principal, subject, "Agent", reason, now)
        state.conn.execute(
            "INSERT INTO watch_notices(id, kb_id, principal, artifact_id, title, reason, "
            "restorable, created_at) VALUES(?,?,?,?,?,?,0,?)",
            notice,
        )
        change_events.noticed(state, [notice])
    return True


def pause_principal(context: ServiceContext, principal: str, reason: str = "access_lost") -> int:
    _set_work(context, principal, run_store.ACTIVE, run_store.PAUSED, reason)
    rows = context.state.rows(
        "SELECT artifact_id FROM artifact_watchers WHERE kb_id=? AND principal=? AND state=?",
        (_kb(context), principal, ACTIVE),
    )
    ids = [str(r["artifact_id"]) for r in rows]
    if not ids:
        return 0
    known = _records(context, ids)
    now = _now()
    notices = [
        (
            _ordered_id("wn"),
            _kb(context),
            principal,
            artifact_id,
            None,
            (known.get(artifact_id) or {}).get("title"),
            reason,
            None,
            None,
            None,
            1,
            now,
        )
        for artifact_id in ids
    ]
    with context.state.conn:
        context.state.conn.executemany(
            "INSERT INTO watch_notices(id, kb_id, principal, artifact_id, question, title, "
            "reason, actor, batch_id, last_answer, restorable, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            notices,
        )
        change_events.noticed(context.state, notices)
        context.state.conn.execute(
            "UPDATE artifact_watchers SET state=?, pause_reason=?, updated_at=? "
            "WHERE kb_id=? AND principal=? AND state=?",
            (PAUSED, reason, now, _kb(context), principal, ACTIVE),
        )
    return len(ids)


def _set_work(
    context: ServiceContext, principal: str, before: str, after: str, reason: str
) -> None:
    trigger = run_store.person_trigger(principal)
    if after == run_store.PAUSED:
        run_store.add_trigger(
            context.state, context.config.knowledge_base_id, trigger, "person", principal
        )
    with workspace_scope.pool():
        context.state.execute(
            "UPDATE run_triggers SET state=?, pause_reason=?, updated_at=? WHERE id=? AND state=? "
            "AND (? OR pause_reason=?)",
            (
                after,
                reason if after == run_store.PAUSED else None,
                _now(),
                trigger,
                before,
                after == run_store.PAUSED,
                reason,
            ),
        )


def resume_principal(context: ServiceContext, principal: str) -> int:
    _set_work(context, principal, run_store.PAUSED, run_store.ACTIVE, "access_lost")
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


def prune_notices(context: ServiceContext, *, now: datetime | None = None) -> None:
    days = int(getattr(context.config.artifacts, "job_retention_days", 30) or 30)
    cutoff = ((now or datetime.now(UTC)) - timedelta(days=days)).isoformat(timespec="seconds")
    context.state.execute(
        "DELETE FROM watch_notices WHERE kb_id=? AND created_at < ?", (_kb(context), cutoff)
    )
