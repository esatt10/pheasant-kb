from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pheasant.services import ServiceContext
from pheasant.sync.queue import DEAD, INFLIGHT, PENDING, QueueUnavailable, queue_from_config

STATES = ("awaiting_claim", "retry_scheduled", "claimed", "claim_lapsed", "dead")


def queue_status(
    context: ServiceContext,
    knowledge_base: str | None,
    *,
    limit: int = 50,
    now: datetime | None = None,
    with_depth: bool = True,
) -> dict[str, Any]:
    kb_id = context.knowledge_base(knowledge_base)
    settings = getattr(context.config.sync, "queue", None)
    backend = str(getattr(settings, "backend", "nats") or "nats").lower()
    queue = queue_from_config(context.config, context.state)
    if queue is None:
        return {
            "knowledge_base": kb_id,
            "enabled": False,
            "backend": None,
            "listing": "not_applicable",
            "depth": None,
            "tasks": [],
            "counts": dict.fromkeys(STATES, 0),
        }
    clock = now or datetime.now(UTC)
    try:
        rows = queue.outstanding(limit=max(1, min(int(limit), 500)))
        depth: dict[str, int] | None = None
        if with_depth or rows is None:
            try:
                depth = queue.depth()
            except QueueUnavailable:
                depth = None
    finally:
        queue.close()
    tasks = [] if rows is None else [_task(row, clock) for row in rows]
    position = 0
    for task in tasks:
        if task["state"] == "awaiting_claim":
            position += 1
            task["position"] = position
    counts = dict.fromkeys(STATES, 0)
    for task in tasks:
        counts[task["state"]] += 1
    return {
        "knowledge_base": kb_id,
        "enabled": True,
        "backend": backend,
        "listing": "unavailable" if rows is None else getattr(queue, "listing", "complete"),
        "depth": depth,
        "tasks": tasks,
        "counts": counts,
    }


def _task(row: dict[str, Any], now: datetime) -> dict[str, Any]:
    status = str(row.get("status") or "")
    visible_at = _parse(row.get("visible_at"))
    enqueued_at = _parse(row.get("enqueued_at"))
    visible = visible_at is None or visible_at <= now
    if status == DEAD:
        state = "dead"
    elif status == INFLIGHT:
        state = "claim_lapsed" if visible_at is not None and visible else "claimed"
    elif status == PENDING:
        state = "awaiting_claim" if visible else "retry_scheduled"
    else:  # pragma: no cover - `outstanding` selects only the three above
        state = "dead"
    owner = row.get("owner")
    return {
        "task_id": str(row.get("id")),
        "request_id": row.get("request_id"),
        "source": str(row.get("source_id") or ""),
        "mode": str(row.get("mode") or ""),
        "state": state,
        "enqueued_at": row.get("enqueued_at"),
        "visible_at": row.get("visible_at"),
        "waiting_seconds": (
            round(max(0.0, (now - enqueued_at).total_seconds()), 1) if enqueued_at else None
        ),
        "claimed_by": str(owner).split(":", 1)[0] if owner and state == "claimed" else None,
        "attempts": int(row.get("attempts") or 0),
        "max_attempts": int(row.get("max_attempts") or 0),
        "last_error": row.get("last_error"),
        "position": None,
    }


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
