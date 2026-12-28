from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import change_events

logger = logging.getLogger(__name__)

BATCH = 500


@dataclass(frozen=True)
class Change:
    id: str
    source_id: str | None
    status: str
    finished_at: str
    details: dict[str, Any]
    retried: bool = False

    @property
    def changed_content(self) -> bool:
        details = self.details or {}
        if "indexed_artifacts" not in details and "removed_artifacts" not in details:
            return True
        return bool(
            details.get("indexed_artifacts")
            or details.get("removed_artifacts")
            or details.get("changed_documents")
        )


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _start(state: Any, kb_id: str, consumer: str) -> bool:
    marker = f"change_acks_v1:{kb_id}:{consumer}"
    if state.rows("SELECT 1 AS x FROM pheasant_schema_meta WHERE key=?", (marker,)):
        return True
    now = _now()
    with state.conn:
        cursor = state.rows(
            "SELECT position_at, position_id FROM change_cursors WHERE consumer=? AND kb_id=?",
            (consumer, kb_id),
        )
        read = "AND (finished_at < ? OR (finished_at = ? AND id <= ?))" if cursor else ""
        params = (
            (cursor[0]["position_at"], cursor[0]["position_at"], cursor[0]["position_id"])
            if cursor
            else ()
        )
        state.conn.execute(
            "INSERT INTO change_acks(consumer, event_id, state, acked_at) "
            "SELECT ?, id, 'done', ? FROM sync_events WHERE event_type='sync.completed' "
            f"AND finished_at IS NOT NULL {read} ON CONFLICT DO NOTHING",
            (consumer, now, *params),
        )
        state.conn.execute(
            "INSERT INTO change_acks(consumer, event_id, state, acked_at) "
            "SELECT ?, id, 'done', ? FROM change_events ON CONFLICT DO NOTHING",
            (consumer, now),
        )
        state.conn.execute(
            "INSERT INTO change_cursors(consumer, kb_id, position_at, position_id, updated_at) "
            "VALUES(?,?,?,'',?) ON CONFLICT(consumer, kb_id) DO UPDATE SET "
            "updated_at=excluded.updated_at",
            (consumer, kb_id, now, now),
        )
        state.conn.execute(
            "INSERT INTO pheasant_schema_meta(key, value, updated_at) VALUES(?,'1',?) "
            "ON CONFLICT(key) DO NOTHING",
            (marker, now),
        )
    return bool(cursor)


def pending(state: Any, kb_id: str, consumer: str, *, limit: int = BATCH) -> list[Change]:
    if not _start(state, kb_id, consumer):
        return []
    rows = state.rows(
        "SELECT e.id, e.source_id, e.status, e.finished_at, e.details_json, "
        "EXISTS (SELECT 1 FROM change_acks r WHERE r.consumer=? AND r.event_id=e.id) AS retried "
        f"FROM sync_events e WHERE {change_events.OPEN} AND e.event_type='sync.completed' "
        "AND e.finished_at IS NOT NULL ORDER BY e.finished_at, e.id LIMIT ?",
        (consumer, consumer, datetime.now(UTC).isoformat(), limit),
    )
    changes = []
    for row in rows:
        try:
            details = json.loads(row["details_json"] or "{}")
        except ValueError:
            details = {}
        changes.append(
            Change(
                id=str(row["id"]),
                source_id=row["source_id"],
                status=str(row["status"]),
                finished_at=str(row["finished_at"]),
                details=details if isinstance(details, dict) else {},
                retried=bool(row["retried"]),
            )
        )
    return changes


def acknowledge(state: Any, consumer: str, changes: Sequence[Change]) -> None:
    change_events.acknowledge(state, consumer, [change.id for change in changes])


Consumer = Callable[[list[Change]], None]


class Runner:
    def __init__(
        self,
        state: Any,
        kb_id: str,
        *,
        lease: Any = None,
        interval_seconds: float = 15.0,
        retry_seconds: Sequence[int] = change_events.RETRY_SECONDS,
    ):
        self.state = state
        self.kb_id = kb_id
        self.lease = lease
        self.interval_seconds = interval_seconds
        self.retry_seconds = tuple(retry_seconds)
        self._consumers: dict[str, Consumer] = {}

    def register(self, name: str, consumer: Consumer) -> None:
        self._consumers[name] = consumer

    def tick(self) -> dict[str, int]:
        if self.lease is not None and not self.lease.try_acquire():
            return {}
        handed: dict[str, int] = {}
        for name, consumer in list(self._consumers.items()):
            try:
                changes = pending(self.state, self.kb_id, name)
            except Exception as exc:  # pragma: no cover - logged, read again next tick
                logger.warning("change feed could not be read for %s: %s", name, exc)
                continue
            handed[name] = 0
            fresh = [change for change in changes if not change.retried]
            for group in [fresh, *([change] for change in changes if change.retried)]:
                if group and self._hand(name, consumer, group):
                    handed[name] += len(group)
        return handed

    def _hand(self, name: str, consumer: Consumer, changes: list[Change]) -> bool:
        try:
            consumer(changes)
        except Exception as exc:
            logger.warning("change feed consumer %s failed: %s", name, exc)
            aside = change_events.postpone(
                self.state,
                name,
                [change.id for change in changes],
                f"{type(exc).__name__}: {exc}",
                waits=self.retry_seconds,
            )
            if aside:
                logger.error(
                    "change feed consumer %s failed %d times on %s; set aside, later changes go on",
                    name,
                    len(self.retry_seconds) + 1,
                    ", ".join(aside),
                )
            return False
        acknowledge(self.state, name, changes)
        return True

    def run(self, stop: threading.Event) -> None:
        try:
            while not stop.wait(self.interval_seconds):
                self.tick()
        finally:
            if self.lease is not None:
                self.lease.release()
