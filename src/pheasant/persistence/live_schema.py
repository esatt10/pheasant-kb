"""DDL for live sources (`federation/`, `services/live_sources.py`).

Kept out of `schema.py`, which the module ratchet wants split rather than
grown; it joins ``CORE_SCHEMA`` there, as `guide_schema` does, and
``REQUIRED_COLUMNS`` joins `_migrate_postgres`'s map so an upgraded region
gets the tables (CLAUDE.md §6, the first trap).
"""

from __future__ import annotations

LIVE_SCHEMA = """
-- One row per call pheasant made to a live source (`federation/audit.py`):
-- who asked, which tool, how long, what came back, and the trace it was part
-- of. Never indexed or cited. Pruned after `RETENTION_DAYS`.
CREATE TABLE IF NOT EXISTS live_calls (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  source_name TEXT NOT NULL,
  action TEXT NOT NULL,
  tool TEXT,
  outcome TEXT NOT NULL,
  results INTEGER NOT NULL DEFAULT 0,
  duration_ms REAL NOT NULL DEFAULT 0,
  error TEXT,
  principal TEXT,
  surface TEXT,
  query_sha256 TEXT,
  query_text TEXT,
  trace_id TEXT,
  span_id TEXT,
  started_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_live_calls_source ON live_calls(kb_id, source_name, started_at);
CREATE INDEX IF NOT EXISTS idx_live_calls_trace ON live_calls(trace_id);

-- A live result someone kept (`federation/keep.py`): indexed as a document of
-- its source by `federation.connector.LiveConnector`, which lists this table.
CREATE TABLE IF NOT EXISTS live_kept_items (
  kb_id TEXT NOT NULL,
  source_name TEXT NOT NULL,
  item_id TEXT NOT NULL,
  title TEXT NOT NULL,
  url TEXT,
  content TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  refresh INTEGER NOT NULL DEFAULT 0,
  kept_by TEXT,
  kept_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, source_name, item_id)
);
"""

#: The newest column of each table, for `_migrate_postgres`'s `required` map.
REQUIRED_COLUMNS = {"live_calls": "started_at", "live_kept_items": "kept_at"}
