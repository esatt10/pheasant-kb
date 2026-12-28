from __future__ import annotations

SCHEMA = """
-- What may start work by itself: one row per trigger (`persistence/run_store.py`).
CREATE TABLE IF NOT EXISTS run_triggers (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  principal TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'active',
  pause_reason TEXT,
  failures INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_run_triggers_person ON run_triggers(kb_id, principal);
-- One piece of work. Only the holder of the newest epoch may spend, save or send.
CREATE TABLE IF NOT EXISTS run_jobs (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  trigger_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  principal TEXT NOT NULL,
  item_id TEXT NOT NULL,
  item_version TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'waiting',
  changes INTEGER NOT NULL DEFAULT 1,
  attempts INTEGER NOT NULL DEFAULT 0,
  epoch BIGINT NOT NULL DEFAULT 0,
  owner TEXT,
  not_before TEXT NOT NULL,
  claimed_at TEXT,
  heartbeat_at TEXT,
  payload_json TEXT NOT NULL DEFAULT '{}',
  cause_json TEXT NOT NULL DEFAULT '{}',
  result_json TEXT,
  error TEXT,
  created_at TEXT NOT NULL,
  finished_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_run_jobs_joining
  ON run_jobs(trigger_id, principal, item_id) WHERE state = 'waiting' AND attempts = 0;
CREATE INDEX IF NOT EXISTS idx_run_jobs_due ON run_jobs(state, not_before);
CREATE INDEX IF NOT EXISTS idx_run_jobs_person ON run_jobs(principal, created_at);
-- Every trigger + person + version already answered, so a repeat makes nothing.
CREATE TABLE IF NOT EXISTS run_keys (
  job_key TEXT PRIMARY KEY,
  job_id TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_run_keys_created ON run_keys(created_at);
-- What was not prepared, as one line per person, day and trigger.
CREATE TABLE IF NOT EXISTS run_digest (
  kb_id TEXT NOT NULL,
  principal TEXT NOT NULL,
  day TEXT NOT NULL,
  trigger_id TEXT NOT NULL,
  changes INTEGER NOT NULL DEFAULT 0,
  reasons_json TEXT NOT NULL DEFAULT '{}',
  examples_json TEXT NOT NULL DEFAULT '[]',
  updated_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, principal, day, trigger_id)
);
-- One send per approved version of an item. An approval works once.
CREATE TABLE IF NOT EXISTS run_sends (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  item_id TEXT NOT NULL,
  item_version TEXT NOT NULL,
  request_json TEXT NOT NULL,
  request_digest TEXT NOT NULL,
  approved_by TEXT NOT NULL,
  approved_at TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'sending',
  error TEXT,
  updated_at TEXT NOT NULL,
  UNIQUE (item_id, item_version)
);
CREATE INDEX IF NOT EXISTS idx_run_sends_state ON run_sends(state, updated_at);
"""

REQUIRED_COLUMNS = {
    "run_triggers": "failures",
    "run_jobs": "epoch",
    "run_keys": "job_id",
    "run_digest": "examples_json",
    "run_sends": "request_digest",
}
