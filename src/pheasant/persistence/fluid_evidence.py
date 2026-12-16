"""Durable private current-cut evidence receipts."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS fluid_evidence_receipts (
  run_id TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  idempotency_key TEXT NOT NULL,
  request_json TEXT NOT NULL,
  receipt_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(owner, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_fluid_evidence_owner ON fluid_evidence_receipts(owner, created_at);
CREATE TABLE IF NOT EXISTS fluid_evidence_versions (
  run_id TEXT PRIMARY KEY, owner TEXT NOT NULL, snapshot_json TEXT NOT NULL,
  created_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'ready'
);
ALTER TABLE fluid_evidence_versions ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'ready';
ALTER TABLE fluid_evidence_versions ADD COLUMN IF NOT EXISTS expires_at TEXT;
"""


def initialize(state):
    with state.backend.conn as conn:
        conn.executescript(SCHEMA)
