from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import workspace_scope
from pheasant.persistence.heartbeat import Heartbeat, HeartbeatWriter

SCHEMA = """
-- One row per long answer being written, on any process (`persistence/answer_slots.py`).
CREATE TABLE IF NOT EXISTS answer_slots (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  heartbeat_at TEXT NOT NULL
);
"""
REQUIRED_COLUMNS = {"answer_slots": "heartbeat_at"}

BEAT_SECONDS = 10.0
STALE_SECONDS = 60.0
LOCK_KEY = 7_401_955


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _stale(seconds: float) -> str:
    return (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()


class Slot:
    def __init__(self, state: Any, slot_id: str, beat_seconds: float) -> None:
        self.state, self.id = state, slot_id
        self._released = False
        self._lock = threading.Lock()
        self._beat = Heartbeat(state, f"answer-slot-{slot_id[-6:]}", self._touch, beat_seconds)
        self._beat.start()

    def _touch(self, writer: HeartbeatWriter) -> bool:
        writer.execute("UPDATE answer_slots SET heartbeat_at=? WHERE id=?", (_now(), self.id))
        return True

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        self._beat.stop()
        with workspace_scope.pool():
            self.state.execute("DELETE FROM answer_slots WHERE id=?", (self.id,))


def take(
    state: Any,
    kind: str,
    limit: int,
    *,
    beat_seconds: float = BEAT_SECONDS,
    stale_seconds: float = STALE_SECONDS,
) -> Slot | None:
    slot_id = f"slot-{uuid.uuid4().hex}"
    with workspace_scope.pool(), state.conn:
        state.conn.execute("SELECT pg_advisory_xact_lock(?)", (LOCK_KEY,))
        state.conn.execute(
            "DELETE FROM answer_slots WHERE heartbeat_at < ?", (_stale(stale_seconds),)
        )
        held = state.rows("SELECT COUNT(*) AS n FROM answer_slots WHERE kind=?", (kind,))
        if limit > 0 and int(held[0]["n"]) >= limit:
            return None
        state.conn.execute(
            "INSERT INTO answer_slots(id, kind, heartbeat_at) VALUES(?,?,?)",
            (slot_id, kind, _now()),
        )
    return Slot(state, slot_id, beat_seconds)
