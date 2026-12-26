from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS upkeep_items (
  id TEXT PRIMARY KEY,
  rule TEXT NOT NULL,
  kb_id TEXT,
  label TEXT NOT NULL,
  path TEXT NOT NULL,
  held_path TEXT,
  root TEXT NOT NULL,
  bytes BIGINT NOT NULL DEFAULT 0,
  reason TEXT NOT NULL,
  state TEXT NOT NULL,
  first_seen_at TEXT NOT NULL,
  checked_at TEXT NOT NULL,
  held_at TEXT,
  remove_after TEXT,
  finished_at TEXT,
  actor TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_upkeep_items_open ON upkeep_items(rule, path)
  WHERE state IN ('unused','moving','held','restoring','removing');
CREATE INDEX IF NOT EXISTS idx_upkeep_items_state ON upkeep_items(state, remove_after);
CREATE TABLE IF NOT EXISTS upkeep_state (
  key TEXT PRIMARY KEY,
  data_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS upkeep_repairs (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  subject TEXT NOT NULL,
  cause TEXT NOT NULL,
  state TEXT NOT NULL,
  tries INTEGER NOT NULL DEFAULT 0,
  tried_day TEXT,
  detail_json TEXT NOT NULL DEFAULT '{}',
  first_at TEXT NOT NULL,
  last_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_upkeep_repairs_state ON upkeep_repairs(state, last_at);
CREATE TABLE IF NOT EXISTS upkeep_requests (
  id TEXT PRIMARY KEY,
  action TEXT NOT NULL,
  data_json TEXT NOT NULL,
  actor TEXT NOT NULL,
  state TEXT NOT NULL,
  result_json TEXT,
  requested_at TEXT NOT NULL,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_upkeep_requests_state ON upkeep_requests(state, requested_at);
CREATE TABLE IF NOT EXISTS sync_event_days (
  day TEXT NOT NULL,
  source_id TEXT NOT NULL,
  status TEXT NOT NULL,
  runs BIGINT NOT NULL DEFAULT 0,
  PRIMARY KEY (day, source_id, status)
);
"""

REQUIRED_COLUMNS = {
    "upkeep_items": "actor",
    "upkeep_state": "data_json",
    "upkeep_repairs": "detail_json",
    "upkeep_requests": "result_json",
    "sync_event_days": "runs",
}


def stamp(moment: datetime | None = None) -> str:
    return (moment or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")


def load(state: Any, key: str) -> dict[str, Any]:
    rows = state.rows("SELECT data_json FROM upkeep_state WHERE key=?", (key,))
    return dict(json.loads(rows[0]["data_json"])) if rows else {}


def save(state: Any, key: str, data: dict[str, Any], *, now: datetime | None = None) -> None:
    state.execute(
        "INSERT INTO upkeep_state(key, data_json, updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET data_json=excluded.data_json, "
        "updated_at=excluded.updated_at",
        (key, json.dumps(data, sort_keys=True, default=str), stamp(now)),
    )
