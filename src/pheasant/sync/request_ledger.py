from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import workspace_scope

logger = logging.getLogger(__name__)

QUEUED = "queued"
CLAIMED = "claimed"
FINISHED = "finished"
CANCELLED = "cancelled"
DEAD = "dead"
EXPIRED = "expired"
OPEN = (QUEUED, CLAIMED)

OPEN_HORIZON_SECONDS = 2 * 24 * 60 * 60
CLOSED_RETENTION_SECONDS = 7 * 24 * 60 * 60

PAYLOAD_KEY = "request_id"


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.isoformat()


def _horizon(now: datetime | None = None) -> str:
    return _iso((now or _now()) - timedelta(seconds=OPEN_HORIZON_SECONDS))


def tracked(task: Any) -> bool:
    payload = getattr(task, "payload", None) or {}
    return not payload.get("operation")


def request_id_of(task: Any) -> str | None:
    value = (getattr(task, "payload", None) or {}).get(PAYLOAD_KEY)
    return str(value) if value else None


@workspace_scope.system()
def record(state: Any, task: Any) -> str | None:
    if state is None or not tracked(task):
        return None
    request_id = request_id_of(task) or uuid.uuid4().hex
    try:
        state.execute(
            "INSERT INTO sync_requests(id, source_id, task_id, mode, state, requested_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state, "
            "requested_at=excluded.requested_at, claimed_at=NULL, claimed_by=NULL, "
            "finished_at=NULL, outcome=NULL WHERE sync_requests.state=?",
            (
                request_id,
                str(task.source_id),
                str(task.id),
                str(getattr(task, "mode", "incremental") or "incremental"),
                QUEUED,
                _iso(_now()),
                DEAD,
            ),
        )
    except Exception:  # noqa: BLE001 - bookkeeping, never a reason to drop a sync
        logger.warning("could not record the sync request for %s", task.source_id, exc_info=True)
        return None
    task.payload[PAYLOAD_KEY] = request_id
    return request_id


@workspace_scope.system()
def discard(state: Any, request_id: str | None) -> None:
    if state is None or not request_id:
        return
    try:
        state.execute(
            "DELETE FROM sync_requests WHERE id=? AND state=?",
            (request_id, QUEUED),
        )
    except Exception:  # noqa: BLE001
        logger.debug("could not discard sync request %s", request_id, exc_info=True)


@dataclass(frozen=True)
class Admission:
    verdict: str
    request_id: str | None = None
    requested_by: str | None = None
    requested_at: str | None = None
    reason: str | None = None

    @property
    def runs(self) -> bool:
        return self.verdict == "run"


RUN = Admission("run")


@workspace_scope.system()
def admit(state: Any, task: Any, owner: str) -> Admission:
    request_id = request_id_of(task)
    if state is None or not request_id or not tracked(task):
        return RUN
    try:
        claimed = state.execute_returning(
            "UPDATE sync_requests SET state=?, claimed_at=?, claimed_by=? "
            "WHERE id=? AND state IN (?,?,?) AND cancel_requested_at IS NULL RETURNING id",
            (CLAIMED, _iso(_now()), owner, request_id, QUEUED, CLAIMED, DEAD),
        )
        if claimed:
            fold(state, task, request_id)
            return Admission("run", request_id)
        rows = state.rows(
            "SELECT state, cancel_requested_at, cancel_requested_by, cancel_reason "
            "FROM sync_requests WHERE id=?",
            (request_id,),
        )
    except Exception:  # noqa: BLE001 - see the docstring
        logger.warning("could not admit sync request %s; running it", request_id, exc_info=True)
        return Admission("run", request_id)
    if not rows:
        return Admission("run", request_id)
    row = rows[0]
    if row["cancel_requested_at"]:
        close(state, request_id, CANCELLED, outcome="cancelled before it started")
        return Admission(
            "cancelled",
            request_id,
            requested_by=row["cancel_requested_by"],
            requested_at=row["cancel_requested_at"],
            reason=row["cancel_reason"],
        )
    if row["state"] in (FINISHED, CANCELLED):
        return Admission("finished", request_id)
    return Admission("run", request_id)


@workspace_scope.system()
def fold(state: Any, task: Any, request_id: str) -> int:
    try:
        return len(
            state.execute_returning(
                "UPDATE sync_requests SET state=?, finished_at=?, outcome=? "
                "WHERE task_id=? AND state=? AND id<>? AND cancel_requested_at IS NULL "
                "RETURNING id",
                (
                    FINISHED,
                    _iso(_now()),
                    f"folded into request {request_id}",
                    str(task.id),
                    QUEUED,
                    request_id,
                ),
            )
        )
    except Exception:  # noqa: BLE001
        logger.debug("could not fold requests into %s", request_id, exc_info=True)
        return 0


@workspace_scope.system()
def close(state: Any, request_id: str | None, final: str, *, outcome: str | None = None) -> None:
    if state is None or not request_id:
        return
    try:
        state.execute(
            "UPDATE sync_requests SET state=?, finished_at=?, outcome=COALESCE(?, outcome) "
            "WHERE id=? AND state IN (?,?)",
            (final, _iso(_now()), outcome, request_id, *OPEN),
        )
    except Exception:  # noqa: BLE001
        logger.debug("could not close sync request %s", request_id, exc_info=True)


@workspace_scope.system()
def release(state: Any, request_id: str | None, *, dead: bool) -> None:
    if state is None or not request_id:
        return
    try:
        state.execute(
            "UPDATE sync_requests SET state=?, claimed_by=NULL WHERE id=? AND state=?",
            (DEAD if dead else QUEUED, request_id, CLAIMED),
        )
    except Exception:  # noqa: BLE001
        logger.debug("could not release sync request %s", request_id, exc_info=True)


@workspace_scope.system()
def cancel_of(state: Any, request_id: str | None) -> dict[str, Any] | None:
    if state is None or not request_id:
        return None
    rows = state.rows(
        "SELECT cancel_requested_at, cancel_requested_by, cancel_reason "
        "FROM sync_requests WHERE id=? AND cancel_requested_at IS NOT NULL",
        (request_id,),
    )
    return dict(rows[0]) if rows else None


def request_cancel(
    state: Any,
    source_id: str,
    *,
    requested_by: str,
    reason: str = "",
    now: str | None = None,
) -> list[dict[str, Any]]:
    stamp = now or _iso(_now())
    return [
        dict(row)
        for row in state.execute_returning(
            "UPDATE sync_requests SET "
            "cancel_requested_by=CASE WHEN cancel_requested_at IS NULL THEN ? "
            "ELSE cancel_requested_by END, "
            "cancel_reason=CASE WHEN cancel_requested_at IS NULL THEN ? ELSE cancel_reason END, "
            "cancel_requested_at=COALESCE(cancel_requested_at, ?), "
            "outcome=CASE WHEN state=? THEN 'cancelled before it started' ELSE outcome END, "
            "finished_at=CASE WHEN state=? THEN ? ELSE finished_at END, "
            "state=CASE WHEN state=? THEN ? ELSE state END "
            "WHERE source_id=? AND state IN (?,?) AND requested_at >= ? "
            "RETURNING id, task_id, mode, state, requested_at, claimed_by, "
            "cancel_requested_at, cancel_requested_by, cancel_reason",
            (
                requested_by,
                reason or None,
                stamp,
                QUEUED,
                QUEUED,
                stamp,
                QUEUED,
                CANCELLED,
                source_id,
                *OPEN,
                _horizon(),
            ),
        )
    ]


def open_requests(
    state: Any, source_id: str | None = None, *, limit: int = 50
) -> list[dict[str, Any]]:
    where = "state IN (?,?) AND requested_at >= ?"
    params: list[Any] = [*OPEN, _horizon()]
    if source_id is not None:
        where += " AND source_id=?"
        params.append(source_id)
    params.append(max(1, int(limit)))
    return [
        dict(row)
        for row in state.rows(
            "SELECT id, source_id, task_id, mode, state, requested_at, claimed_at, claimed_by, "
            f"cancel_requested_at FROM sync_requests WHERE {where} "
            "ORDER BY requested_at LIMIT ?",
            tuple(params),
        )
    ]


@workspace_scope.system()
def prune(state: Any, *, now: datetime | None = None) -> int:
    moment = now or _now()
    expired = state.execute_returning(
        "UPDATE sync_requests SET state=?, finished_at=?, outcome='never closed' "
        "WHERE state IN (?,?) AND requested_at < ? RETURNING id",
        (EXPIRED, _iso(moment), *OPEN, _horizon(moment)),
    )
    deleted = state.execute_returning(
        "DELETE FROM sync_requests WHERE state NOT IN (?,?) AND "
        "COALESCE(finished_at, requested_at) < ? RETURNING id",
        (*OPEN, _iso(moment - timedelta(seconds=CLOSED_RETENTION_SECONDS))),
    )
    return len(expired) + len(deleted)
