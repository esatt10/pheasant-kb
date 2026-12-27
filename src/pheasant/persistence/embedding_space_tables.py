from __future__ import annotations

SCHEMA = """
CREATE TABLE IF NOT EXISTS embedding_spaces (
  kb_id TEXT NOT NULL,
  space_id TEXT NOT NULL,
  entry_id TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  identity_json TEXT NOT NULL,
  state TEXT NOT NULL,
  built BIGINT NOT NULL DEFAULT 0,
  expected BIGINT NOT NULL DEFAULT 0,
  checks_json TEXT NOT NULL DEFAULT '{}',
  note TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  serving_at TEXT,
  retire_after TEXT,
  PRIMARY KEY (kb_id, space_id)
);
CREATE TABLE IF NOT EXISTS embedding_pointer (
  kb_id TEXT PRIMARY KEY,
  space_id TEXT NOT NULL,
  previous_space_id TEXT,
  generation BIGINT NOT NULL,
  swept_at TEXT,
  updated_at TEXT NOT NULL
);
"""

REQUIRED_COLUMNS = {"embedding_spaces": "retire_after", "embedding_pointer": "swept_at"}
