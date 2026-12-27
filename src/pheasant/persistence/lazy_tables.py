from __future__ import annotations

from typing import Any

from pheasant.persistence import schema_check

CUT_MASKS = """
CREATE TABLE IF NOT EXISTS fluid_cut_masks (
  cut_hash TEXT NOT NULL,
  revision_fingerprint TEXT NOT NULL,
  artifact_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  relative_path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  compiled_at TEXT NOT NULL,
  PRIMARY KEY(cut_hash, artifact_id)
);
CREATE INDEX IF NOT EXISTS idx_fluid_cut_masks_source
  ON fluid_cut_masks(cut_hash, source_id, relative_path);
"""
RECEIPTS = """
CREATE TABLE IF NOT EXISTS table_pilot_receipts (
  id TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  payload TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""

TABLES = {"fluid_cut_masks": CUT_MASKS, "table_pilot_receipts": RECEIPTS}


def ensure(store: Any, table: str) -> None:
    if schema_check.have(store, table):
        return
    if not schema_check.managed(store):
        raise schema_check.SchemaNotReady(
            f"{table} is missing. Run `{schema_check.MIGRATE_COMMAND}` with the migration login."
        )
    with store.conn:
        store.conn.executescript(TABLES[table])
