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
CREATE TABLE IF NOT EXISTS evidence_dictionary (
  id SERIAL PRIMARY KEY,
  kind TEXT NOT NULL,
  value TEXT NOT NULL,
  UNIQUE(kind, value)
);
CREATE TABLE IF NOT EXISTS evidence_receipts_v2 (
  run_id TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  kind TEXT NOT NULL,
  query_text TEXT NOT NULL,
  codec TEXT NOT NULL DEFAULT 'zlib-dict-v1',
  payload_bytes BYTEA NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evidence_postings (
  origin TEXT NOT NULL,
  document_id TEXT NOT NULL,
  chunk_id TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  run_id TEXT NOT NULL,
  owner TEXT NOT NULL,
  stage TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_evidence_postings_owner_doc
  ON evidence_postings(owner, origin, document_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_evidence_postings_doc_sha
  ON evidence_postings(origin, document_id, sha256);
"""


def initialize(state):
    with state.backend.conn as conn:
        conn.executescript(SCHEMA)
