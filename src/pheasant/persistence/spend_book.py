from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable, Sequence
from contextvars import copy_context
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import workspace_scope

SCHEMA = """
-- What each limit has spent and set aside (`persistence/spend_book.py`).
CREATE TABLE IF NOT EXISTS spend_buckets (
  bucket TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  spent_micros BIGINT NOT NULL DEFAULT 0,
  reserved_micros BIGINT NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL
);
-- One row per paid call: its most, set aside before it is sent, and what it cost.
CREATE TABLE IF NOT EXISTS spend_reservations (
  id TEXT PRIMARY KEY,
  buckets_json TEXT NOT NULL,
  kind TEXT NOT NULL,
  model TEXT NOT NULL DEFAULT '',
  job_id TEXT NOT NULL DEFAULT '',
  max_micros BIGINT NOT NULL,
  actual_micros BIGINT,
  state TEXT NOT NULL DEFAULT 'held',
  created_at TEXT NOT NULL,
  settled_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_spend_reservations_state
  ON spend_reservations(state, created_at);
CREATE INDEX IF NOT EXISTS idx_spend_reservations_job
  ON spend_reservations(job_id, created_at);
"""

REQUIRED_COLUMNS = {"spend_buckets": "reserved_micros", "spend_reservations": "settled_at"}

HELD, SETTLED, RELEASED, LOST = "held", "settled", "released", "lost"


def micros(dollars: float) -> int:
    return round(dollars * 1_000_000)


@dataclass(frozen=True)
class Bucket:
    key: str
    kind: str
    limit_micros: int | None
    floor_micros: int = 0


class NoRoom(Exception):
    def __init__(self, bucket: Bucket, used_micros: int, asked_micros: int) -> None:
        self.bucket = bucket
        self.used_micros = used_micros
        self.asked_micros = asked_micros
        super().__init__(f"{bucket.kind} has no room for this call")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def apart(state: Any, work: Callable[[], Any]) -> Any:
    if state.backend.reads_from_any_thread():
        with workspace_scope.pool():
            return work()
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            with workspace_scope.pool():
                outcome["value"] = work()
        except BaseException as exc:  # noqa: BLE001 - raised again on the caller's thread
            outcome["error"] = exc

    thread = threading.Thread(target=copy_context().run, args=(run,), name="pheasant-spend")
    thread.start()
    thread.join()
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


def _marks(values: Sequence[Any]) -> str:
    return ",".join("?" * len(values))


def _locked(state: Any, keys: Sequence[str]) -> dict[str, dict[str, Any]]:
    rows = state.rows(
        "SELECT bucket, spent_micros, reserved_micros FROM spend_buckets "
        f"WHERE bucket IN ({_marks(keys)}) ORDER BY bucket FOR UPDATE",
        tuple(keys),
    )
    return {str(row["bucket"]): dict(row) for row in rows}


def take(
    state: Any,
    buckets: Sequence[Bucket],
    max_micros: int,
    *,
    kind: str,
    model: str = "",
    job_id: str = "",
    verify: Callable[[Any], None] | None = None,
) -> str:
    ordered = sorted({bucket.key: bucket for bucket in buckets}.values(), key=lambda b: b.key)
    keys = [bucket.key for bucket in ordered]
    asked = max(0, int(max_micros))
    reservation = f"spend-{uuid.uuid4().hex}"

    def work() -> str:
        now = _now()
        with state.conn:
            if verify is not None:
                verify(state)
            held = _locked(state, keys)
            if len(held) < len(keys):
                for bucket in ordered:
                    if bucket.key not in held:
                        state.conn.execute(
                            "INSERT INTO spend_buckets(bucket, kind, spent_micros, updated_at) "
                            "VALUES(?,?,?,?) ON CONFLICT(bucket) DO NOTHING",
                            (bucket.key, bucket.kind, max(0, int(bucket.floor_micros)), now),
                        )
                held = _locked(state, keys)
            for bucket in ordered:
                row = held[bucket.key]
                used = max(int(row["spent_micros"]), int(bucket.floor_micros)) + int(
                    row["reserved_micros"]
                )
                if bucket.limit_micros is not None and (
                    used >= bucket.limit_micros or used + asked > bucket.limit_micros
                ):
                    raise NoRoom(bucket, used, asked)
            state.conn.execute(
                "UPDATE spend_buckets SET reserved_micros=reserved_micros+?, updated_at=? "
                f"WHERE bucket IN ({_marks(keys)})",
                (asked, now, *keys),
            )
            state.conn.execute(
                "INSERT INTO spend_reservations(id, buckets_json, kind, model, job_id, "
                "max_micros, state, created_at) VALUES(?,?,?,?,?,?,?,?)",
                (reservation, json.dumps(keys), kind, model, job_id, asked, HELD, now),
            )
        return reservation

    return apart(state, work)


def close(state: Any, reservation: str, actual_micros: int, outcome: str = SETTLED) -> bool:
    def work() -> bool:
        now = _now()
        with state.conn:
            rows = state.rows(
                "SELECT buckets_json, max_micros, actual_micros, state FROM spend_reservations "
                "WHERE id=? FOR UPDATE",
                (reservation,),
            )
            if not rows or rows[0]["state"] in (SETTLED, RELEASED):
                return False
            row = rows[0]
            keys = json.loads(row["buckets_json"])
            freed = int(row["max_micros"]) if row["state"] == HELD else 0
            added = int(actual_micros) - (0 if row["state"] == HELD else int(row["actual_micros"]))
            _locked(state, keys)
            state.conn.execute(
                "UPDATE spend_buckets SET reserved_micros=reserved_micros-?, "
                "spent_micros=spent_micros+?, updated_at=? "
                f"WHERE bucket IN ({_marks(keys)})",
                (freed, added, now, *keys),
            )
            state.conn.execute(
                "UPDATE spend_reservations SET state=?, actual_micros=?, settled_at=? WHERE id=?",
                (outcome, int(actual_micros), now, reservation),
            )
        return True

    return bool(apart(state, work))


def write_off(state: Any, *, older_than_seconds: float, limit: int = 200) -> int:
    before = (datetime.now(UTC) - timedelta(seconds=older_than_seconds)).isoformat()
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT id, max_micros FROM spend_reservations WHERE state=? AND created_at<? "
            "ORDER BY created_at LIMIT ?",
            (HELD, before, limit),
        )
    return sum(close(state, str(row["id"]), int(row["max_micros"]), LOST) for row in rows)


def used(state: Any, keys: Sequence[str]) -> dict[str, dict[str, int]]:
    if not keys:
        return {}
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT bucket, spent_micros, reserved_micros FROM spend_buckets "
            f"WHERE bucket IN ({_marks(keys)})",
            tuple(keys),
        )
    return {
        str(row["bucket"]): {
            "spent": int(row["spent_micros"]),
            "reserved": int(row["reserved_micros"]),
        }
        for row in rows
    }
