from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

BATCH = 500


@dataclass(frozen=True)
class Change:
    id: str
    source_id: str | None
    status: str
    finished_at: str
    details: dict[str, Any]

    @property
    def changed_content(self) -> bool:
        details = self.details or {}
        if "indexed_artifacts" not in details and "removed_artifacts" not in details:
            return True
        return bool(details.get("indexed_artifacts") or details.get("removed_artifacts"))


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def position(state: Any, kb_id: str, consumer: str) -> tuple[str, str] | None:
    rows = state.rows(
        "SELECT position_at, position_id FROM change_cursors WHERE consumer=? AND kb_id=?",
        (consumer, kb_id),
    )
    if not rows:
        return None
    return str(rows[0]["position_at"] or ""), str(rows[0]["position_id"] or "")


def latest(state: Any) -> tuple[str, str] | None:
    rows = state.rows(
        "SELECT finished_at, id FROM sync_events WHERE event_type='sync.completed' "
        "AND finished_at IS NOT NULL ORDER BY finished_at DESC, id DESC LIMIT 1"
    )
    if not rows:
        return None
    return str(rows[0]["finished_at"]), str(rows[0]["id"])


def advance(state: Any, kb_id: str, consumer: str, to: tuple[str, str]) -> None:
    at, event_id = to
    state.execute(
        "INSERT INTO change_cursors(consumer, kb_id, position_at, position_id, updated_at) "
        "VALUES(?,?,?,?,?) ON CONFLICT(consumer, kb_id) DO UPDATE SET "
        "position_at=excluded.position_at, position_id=excluded.position_id, "
        "updated_at=excluded.updated_at "
        "WHERE change_cursors.position_at < excluded.position_at "
        "OR (change_cursors.position_at = excluded.position_at "
        "AND change_cursors.position_id < excluded.position_id)",
        (consumer, kb_id, at, event_id, _now()),
    )


def pending(state: Any, kb_id: str, consumer: str, *, limit: int = BATCH) -> list[Change]:
    cursor = position(state, kb_id, consumer)
    if cursor is None:
        newest = latest(state)
        advance(state, kb_id, consumer, newest or (_now(), ""))
        return []
    at, event_id = cursor
    rows = state.rows(
        "SELECT id, source_id, status, finished_at, details_json FROM sync_events "
        "WHERE event_type='sync.completed' AND finished_at IS NOT NULL "
        "AND (finished_at > ? OR (finished_at = ? AND id > ?)) "
        "ORDER BY finished_at, id LIMIT ?",
        (at, at, event_id, limit),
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
            )
        )
    return changes


Consumer = Callable[[list[Change]], None]


class Runner:
    def __init__(
        self,
        state: Any,
        kb_id: str,
        *,
        lease: Any = None,
        interval_seconds: float = 15.0,
    ):
        self.state = state
        self.kb_id = kb_id
        self.lease = lease
        self.interval_seconds = interval_seconds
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
                if not changes:
                    handed[name] = 0
                    continue
                consumer(changes)
                last = changes[-1]
                advance(self.state, self.kb_id, name, (last.finished_at, last.id))
                handed[name] = len(changes)
            except Exception as exc:  # pragma: no cover - logged, retried next tick
                logger.warning("change feed consumer %s failed: %s", name, exc)
        return handed

    def run(self, stop: threading.Event) -> None:
        try:
            while not stop.wait(self.interval_seconds):
                self.tick()
        finally:
            if self.lease is not None:
                self.lease.release()
