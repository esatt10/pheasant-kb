from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

SCHEMA = """
-- What an answer's late checks found (`services/answer_late.py`), read back by
-- the answer's receipt by the person who asked. Kept an hour.
CREATE TABLE IF NOT EXISTS answer_checks (
  run_id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  owner TEXT NOT NULL,
  status TEXT NOT NULL,
  result_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_answer_checks_created ON answer_checks(created_at);
"""

REQUIRED_COLUMNS = {"answer_checks": "updated_at"}
KEPT_SECONDS = 3600


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds")


def _now() -> datetime:
    return datetime.now(UTC)


def begin(state: Any, run_id: str, kb_id: str, owner: str, told: dict[str, Any]) -> None:
    now = _now()
    state.execute(
        "DELETE FROM answer_checks WHERE created_at < ?",
        (_stamp(now - timedelta(seconds=KEPT_SECONDS)),),
    )
    state.execute(
        "INSERT INTO answer_checks(run_id, kb_id, owner, status, result_json, created_at, "
        "updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET "
        "status=excluded.status, result_json=excluded.result_json, updated_at=excluded.updated_at "
        "WHERE answer_checks.owner=excluded.owner",
        (run_id, kb_id, owner, "running", json.dumps(told), _stamp(now), _stamp(now)),
    )


def finish(state: Any, run_id: str, owner: str, status: str, told: dict[str, Any]) -> None:
    state.execute(
        "UPDATE answer_checks SET status=?, result_json=?, updated_at=? WHERE run_id=? AND owner=?",
        (status, json.dumps(told, default=str), _stamp(_now()), run_id, owner),
    )


def read(state: Any, run_id: str, owner: str) -> dict[str, Any] | None:
    since = _stamp(_now() - timedelta(seconds=KEPT_SECONDS))
    rows = state.rows(
        "SELECT status, result_json, created_at, updated_at FROM answer_checks "
        "WHERE run_id=? AND owner=? AND created_at >= ?",
        (run_id, owner, since),
    )
    if not rows:
        return None
    row = dict(rows[0])
    age = (_now() - datetime.fromisoformat(str(row["updated_at"]))).total_seconds()
    return {**row, "result": json.loads(row["result_json"] or "{}"), "age_seconds": age}


def forget(state: Any) -> None:
    state.execute("DELETE FROM answer_checks", ())
