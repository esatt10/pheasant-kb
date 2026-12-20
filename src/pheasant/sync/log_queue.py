from __future__ import annotations

import logging
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pheasant.sync.queue import (
    DEFAULT_VISIBILITY_SECONDS,
    IndexTask,
    NatsQueue,
    TaskQueue,
)
from pheasant.telemetry.interactions import (
    COLUMNS,
    INSERT_SQL,
    InteractionEvent,
    events_from_batch,
    read_spool,
)
from pheasant.telemetry.metrics import REGISTRY
from pheasant.telemetry.spans import instrument

logger = logging.getLogger(__name__)

DEFAULT_LOG_VISIBILITY_SECONDS = 120.0

DEFAULT_LOG_MAX_ATTEMPTS = 2


@dataclass
class LogTask:
    id: str
    payload: dict[str, Any] = field(default_factory=dict)
    attempts: int = 0
    max_attempts: int = DEFAULT_LOG_MAX_ATTEMPTS
    publish_id: str = field(default_factory=lambda: uuid.uuid4().hex, repr=False, compare=False)
    handle: Any = None

    @property
    def kind(self) -> str:
        return str(self.payload.get("kind") or "interactions")

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "attempts": self.attempts,
            "max_attempts": self.max_attempts,
        }


LOG_SOURCE_PREFIX = "__logs__:"


def log_source(kb_id: Any) -> str:
    return f"{LOG_SOURCE_PREFIX}{kb_id or 'default'}"


class NatsLogQueue(NatsQueue):
    def __init__(self, *args: Any, max_attempts: int = DEFAULT_LOG_MAX_ATTEMPTS, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.max_attempts = int(max_attempts)

    def publish_batch(self, task_id: str, payload: dict[str, Any]) -> Any:
        return self.publish(
            IndexTask(
                id=task_id,
                source_id=log_source(payload.get("kb_id")),
                mode="logs",
                payload=payload,
                max_attempts=self.max_attempts,
            )
        )


def log_queue_from_config(config: Any, state: Any) -> TaskQueue | None:
    settings = getattr(getattr(config, "observability", None), "interactions", None)
    queue_settings = getattr(settings, "queue", None)
    if settings is None or queue_settings is None:
        return None
    if not getattr(settings, "enabled", False) or not getattr(queue_settings, "enabled", False):
        return None

    attempts = int(getattr(queue_settings, "max_attempts", DEFAULT_LOG_MAX_ATTEMPTS))
    backend = str(getattr(queue_settings, "backend", "nats") or "nats").lower()
    if backend != "nats":
        raise ValueError(
            f"observability.interactions.queue.backend is {backend!r}; the log queue "
            "is NATS JetStream (`nats`). The database-backed `local` queue was removed in 2.0."
        )
    del state
    return NatsLogQueue(
        servers=list(getattr(config.sync.queue, "nats_servers", []) or []),
        stream=str(getattr(queue_settings, "nats_stream", "PHEASANT_LOGS")),
        subject=str(getattr(queue_settings, "nats_subject", "pheasant.logs.batches")),
        durable=str(getattr(queue_settings, "nats_durable", "pheasant-loggers")),
        max_attempts=attempts,
    )


def _iso(instant: datetime) -> str:
    return instant.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def write_events(state: Any, events: list[InteractionEvent]) -> int:
    writable = [event for event in events if event.is_writable]
    if not writable:
        return 0
    with state.conn:
        for event in writable:
            state.conn.execute(INSERT_SQL, event.as_row())
    return len(writable)


def hot_row_count(state: Any) -> int:
    rows = state.rows("SELECT COUNT(*) AS c FROM interaction_events", ())
    return int(rows[0]["c"]) if rows else 0


def ingest_spool(state: Any, root: Path) -> int:
    total = 0
    for path, events in read_spool(root):
        try:
            total += write_events(state, events)
            path.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 - one bad spool file must not stop the rest
            logger.warning("Could not ingest interaction spool %s", path, exc_info=True)
    return total


def cold_partition_dir(exports_path: Path | str, day: str) -> Path:
    return Path(exports_path) / "interactions" / f"dt={day}"


def roll(
    state: Any,
    settings: Any,
    *,
    exports_path: Path | str,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    retention = int(getattr(settings, "hot_retention_days", 7) or 0)
    limit = max(1, int(getattr(settings, "max_rows_per_pass", 50_000) or 50_000))
    cold = bool(getattr(settings, "cold_enabled", False))
    report: dict[str, Any] = {
        "rolled": 0,
        "partitions": [],
        "disposition": "cold" if cold else "dropped",
    }

    cutoff = _iso(now - timedelta(days=retention))
    rows = state.rows(
        f"SELECT {','.join(COLUMNS)} FROM interaction_events "
        "WHERE started_at < ? ORDER BY started_at LIMIT ?",
        (cutoff, limit),
    )
    if not rows:
        return report

    by_day: dict[str, list[Any]] = {}
    for row in rows:
        day = str(row["started_at"])[:10] or "unknown"
        by_day.setdefault(day, []).append(row)

    ids: list[str] = []
    if not cold:
        ids = [str(row["id"]) for row in rows]
    else:
        archived_days: list[str] = []
        deferred: dict[str, str] = {}
        for day, day_rows in sorted(by_day.items()):
            try:
                written = _write_partition(exports_path, day, day_rows)
            except Exception as exc:  # noqa: BLE001 - one bad day must not cost the rest
                logger.warning(
                    "Could not archive interaction partition dt=%s; its rows stay in "
                    "the hot store and will be retried",
                    day,
                    exc_info=True,
                )
                deferred[day] = f"{type(exc).__name__}: {exc}"
                continue
            if written is None:
                continue
            report["partitions"].append(str(written))
            archived_days.append(day)
        if deferred:
            report["deferred_partitions"] = deferred
        droppable = [day for day in by_day if day not in archived_days and day not in deferred]
        ids = [str(row["id"]) for day in (*archived_days, *droppable) for row in by_day[day]]
        if droppable:
            report["cold_unavailable"] = True
            report["disposition"] = "cold_partial" if archived_days else "dropped"
        elif deferred and archived_days:
            report["disposition"] = "cold_partial"

    if not ids:
        return report
    _delete_ids(state, ids)
    report["rolled"] = len(ids)
    REGISTRY.inc(
        "pheasant_log_rolled_rows_total",
        float(len(ids)),
        disposition=report["disposition"],
    )
    return report


def _delete_ids(state: Any, ids: list[str]) -> None:
    CHUNK = 500
    with state.conn:
        for start in range(0, len(ids), CHUNK):
            batch = ids[start : start + CHUNK]
            placeholders = ",".join("?" for _ in batch)
            state.conn.execute(
                f"DELETE FROM interaction_events WHERE id IN ({placeholders})", tuple(batch)
            )


def _write_partition(exports_path: Path | str, day: str, rows: list[Any]) -> Path | None:
    from pheasant import analytics

    try:
        duckdb = analytics.duckdb_module()
    except analytics.AnalyticsUnavailable:
        logger.warning(
            "observability.interactions.cold_enabled is set but the [analytics] extra "
            "is not installed; expired rows will be dropped instead of archived."
        )
        return None

    directory = cold_partition_dir(exports_path, day)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    target = directory / f"part-{stamp}.parquet"

    connection = duckdb.connect(":memory:")
    try:
        connection.execute(f"SET memory_limit='{analytics._MEMORY_LIMIT}'")
        connection.execute(f"CREATE TABLE part({','.join(f'{name} VARCHAR' for name in COLUMNS)})")
        placeholders = ",".join("?" for _ in COLUMNS)
        connection.executemany(
            f"INSERT INTO part VALUES({placeholders})",
            [
                tuple(None if row[name] is None else str(row[name]) for name in COLUMNS)
                for row in rows
            ],
        )
        connection.execute(
            f"COPY part TO '{target.as_posix()}' "
            f"(FORMAT PARQUET, ROW_GROUP_SIZE {analytics._ROW_GROUP_SIZE})"
        )
    finally:
        connection.close()
    return target


def drop_expired_partitions(
    exports_path: Path | str, settings: Any, *, now: datetime | None = None
) -> list[str]:
    retention = getattr(settings, "cold_retention_days", None)
    if retention is None:
        return []
    now = now or datetime.now(UTC)
    cutoff = (now - timedelta(days=int(retention))).strftime("%Y-%m-%d")
    root = Path(exports_path) / "interactions"
    if not root.is_dir():
        return []
    dropped: list[str] = []
    for directory in sorted(root.glob("dt=*")):
        day = directory.name[3:]
        if day < cutoff:
            shutil.rmtree(directory, ignore_errors=True)
            dropped.append(day)
    return dropped


@instrument("pheasant.logger.batch", kind="CONSUMER", attributes={"messaging.system": "nats"})
def handle_batch(state: Any, task: LogTask) -> int:
    return write_events(state, events_from_batch(task.payload))


def publish_depth(queue: TaskQueue | None) -> None:
    if queue is None:
        return
    try:
        depth = queue.depth() or {}
    except Exception:  # noqa: BLE001 - a scrape must not fail on a queue hiccup
        return
    for status, count in depth.items():
        REGISTRY.set("pheasant_log_queue_depth", float(count), status=str(status))
    REGISTRY.set("pheasant_log_dead_letters", float(depth.get("dead", 0)))


def run_log_maintenance(
    state: Any,
    config: Any,
    *,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    settings = getattr(getattr(config, "observability", None), "interactions", None)
    if settings is None or not getattr(settings, "enabled", False):
        return None

    report: dict[str, Any] = {}
    spool = getattr(settings, "spool_path", None)
    if spool:
        report["spooled"] = ingest_spool(state, Path(spool))

    exports_path = getattr(config.pheasant, "exports_path", None) or Path("exports")
    report.update(roll(state, settings, exports_path=exports_path, now=now))
    dropped = drop_expired_partitions(exports_path, settings, now=now)
    if dropped:
        report["dropped_partitions"] = dropped
    REGISTRY.set("pheasant_interaction_rows", float(hot_row_count(state)))
    return report


__all__ = [
    "DEFAULT_LOG_MAX_ATTEMPTS",
    "DEFAULT_LOG_VISIBILITY_SECONDS",
    "DEFAULT_VISIBILITY_SECONDS",
    "LogTask",
    "cold_partition_dir",
    "drop_expired_partitions",
    "handle_batch",
    "hot_row_count",
    "ingest_spool",
    "log_queue_from_config",
    "publish_depth",
    "roll",
    "run_log_maintenance",
    "write_events",
]
