from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

SCHEMA = """
-- How long each stage took, as counts per duration bucket per day
-- (`telemetry/stage_ledger.py`). `bucket` is a power of 1.2 milliseconds.
CREATE TABLE IF NOT EXISTS stage_latency_daily (
  kb_id TEXT NOT NULL,
  day TEXT NOT NULL,
  kind TEXT NOT NULL,
  surface TEXT NOT NULL,
  stage TEXT NOT NULL,
  bucket INTEGER NOT NULL,
  n BIGINT NOT NULL DEFAULT 0,
  PRIMARY KEY (kb_id, day, kind, surface, stage, bucket)
);
"""

REQUIRED_COLUMNS = {"stage_latency_daily": "n"}
KEPT_DAYS = 30

Key = tuple[str, str, str, str, str, int]


def add(state: Any, rows: dict[Key, int]) -> None:
    with state.conn:
        for key in sorted(rows):
            state.conn.execute(
                "INSERT INTO stage_latency_daily(kb_id, day, kind, surface, stage, bucket, n) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(kb_id, day, kind, surface, stage, bucket) "
                "DO UPDATE SET n=stage_latency_daily.n + excluded.n",
                (*key, int(rows[key])),
            )


def read(state: Any, kb_id: str, since: str) -> Iterable[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            "SELECT kind, surface, stage, bucket, SUM(n) AS n FROM stage_latency_daily "
            "WHERE kb_id=? AND day >= ? GROUP BY kind, surface, stage, bucket",
            (kb_id, since),
        )
    ]


def sweep(state: Any) -> None:
    before = (datetime.now(UTC) - timedelta(days=KEPT_DAYS)).date().isoformat()
    state.execute("DELETE FROM stage_latency_daily WHERE day < ?", (before,))
