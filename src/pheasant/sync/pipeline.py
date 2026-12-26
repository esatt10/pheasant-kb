from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import workspace_scope

SCHEDULES = ("auto", "manual")
MAX_DEFERRAL_INTERVALS = 4
CADENCES = (900, 1800, 3600, 7200, 21600, 43200, 86400, 604800)
SCHEDULE_SECTION = "sync_schedule"
_DEFAULT_INTERVAL: ContextVar[tuple[int | None] | None] = ContextVar(
    "pheasant_default_interval", default=None
)


class PipelineDeleted(ValueError):
    status = 409
    code = "PIPELINE_DELETED"
    retryable = False

    def __init__(self, name: str) -> None:
        super().__init__(
            f"{name}'s sync pipeline was deleted, so nothing syncs it. Restore the pipeline "
            "on the Syncs page (or configure_sync_pipeline with pipeline=true) to sync it again."
        )


def runs_automatically(source: Any) -> bool:
    sync = source.sync
    return (
        bool(getattr(source, "enabled", True))
        and getattr(sync, "pipeline", True)
        and getattr(sync, "schedule", "auto") == "auto"
        and not getattr(sync, "paused", False)
    )


@contextmanager
def one_default_interval(config: Any, state: Any) -> Iterator[None]:
    token = _DEFAULT_INTERVAL.set((default_interval(config, state),))
    try:
        yield
    finally:
        _DEFAULT_INTERVAL.reset(token)


def default_interval(config: Any, state: Any) -> int | None:
    held = _DEFAULT_INTERVAL.get()
    if held is not None:
        return held[0]
    scheduler = getattr(getattr(config, "sync", None), "scheduler", None)
    configured = getattr(scheduler, "default_source_interval_seconds", None)
    try:
        with workspace_scope.pool():
            rows = state.rows(
                "SELECT data_json FROM region_settings WHERE kb_id=? AND section=?",
                (config.knowledge_base_id, SCHEDULE_SECTION),
            )
    except Exception:  # noqa: BLE001 - a store without the table has no override
        rows = []
    if rows:
        data = json.loads(rows[0]["data_json"] or "{}")
        if "default_source_interval_seconds" in data:
            return data["default_source_interval_seconds"] or None
    return configured or None


def interval_of(source: Any, default: int | None) -> int:
    own = getattr(source.sync, "min_interval_seconds", None)
    return int(own if own is not None else (default or 0))


def beat_sources(
    sources: Any,
    state: Any,
    *,
    queue: Any = None,
    now: Any = None,
    default_interval: int | None = None,
) -> list[Any]:
    from pheasant.sync.failures import not_paused

    candidates = not_paused([s for s in sources if runs_automatically(s)], state)
    paced = {s.name for s in candidates if _paced(s, default_interval)}
    if not paced:
        return candidates
    now = now or datetime.now(UTC)
    busy: bool | None = None
    due = []
    for source in candidates:
        if source.name not in paced:
            due.append(source)
            continue
        interval = interval_of(source, default_interval)
        waited = _seconds_since_indexed(state, source.name, now)
        if waited is not None and waited < interval:
            continue
        if getattr(source.sync, "yield_to_content", False):
            overdue = waited is None or waited >= interval * MAX_DEFERRAL_INTERVALS
            if busy is None:
                busy = content_busy(state, queue, paced)
            if busy and not overdue:
                continue
        due.append(source)
    return sorted(due, key=lambda s: bool(getattr(s.sync, "yield_to_content", False)))


def _paced(source: Any, default: int | None = None) -> bool:
    return bool(interval_of(source, default) or getattr(source.sync, "yield_to_content", False))


def _seconds_since_indexed(state: Any, name: str, now: datetime) -> float | None:
    try:
        rows = state.rows("SELECT last_indexed_at FROM sources WHERE name=?", (name,))
        stamp = next((r["last_indexed_at"] for r in rows if r["last_indexed_at"]), None)
        if not stamp:
            return None
        then = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        if then.tzinfo is None:
            then = then.replace(tzinfo=UTC)
        return (now - then).total_seconds()
    except Exception:  # noqa: BLE001 - unknown is "due", never "skip forever"
        return None


def content_busy(state: Any, queue: Any, exclude: set[str]) -> bool:
    from pheasant.sync.locks import SOURCE_STALE_SECONDS
    from pheasant.sync.queue import INFLIGHT, PENDING

    fresh = (datetime.now(UTC) - timedelta(seconds=SOURCE_STALE_SECONDS)).isoformat()
    try:
        for row in state.rows("SELECT source_id FROM sync_runs WHERE heartbeat_at >= ?", (fresh,)):
            if str(row["source_id"]) not in exclude:
                return True
    except Exception:  # noqa: BLE001
        pass
    if queue is None:
        return False
    try:
        listed = queue.outstanding(200)
        if listed is not None:
            return any(
                task.get("status") in (PENDING, INFLIGHT)
                and str(task.get("source_id")) not in exclude
                for task in listed
            )
        depth = queue.depth()
        return bool(depth.get("pending") or depth.get("inflight"))
    except Exception:  # noqa: BLE001
        return False


def startup_sources(sources: Any, config: Any = None) -> list[str]:
    scheduler = getattr(getattr(config, "sync", None), "scheduler", None)
    if scheduler is not None and getattr(scheduler, "startup_sync", True) is False:
        return []
    return [s.name for s in sources if s.sync.on_startup and runs_automatically(s)]


def require_pipeline(source: Any) -> None:
    if not getattr(source.sync, "pipeline", True):
        raise PipelineDeleted(str(source.name))


def state_of(source: Any) -> str:
    sync = source.sync
    if not getattr(sync, "pipeline", True):
        return "deleted"
    if getattr(sync, "schedule", "auto") != "auto":
        return "manual"
    if getattr(sync, "paused", False):
        return "paused"
    return "scheduled"
