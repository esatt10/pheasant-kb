"""DDL for Team ready: source owners, verified answers and the audit trail.

Kept beside `live_schema` rather than in `schema.py`, which the module ratchet
wants split; it joins ``CORE_SCHEMA`` there, and ``REQUIRED_COLUMNS`` joins
`_migrate_postgres`'s map so an upgraded region gets the tables (CLAUDE.md §6,
the first trap). :func:`protect` makes ``audit_events`` append-only the way
`usage_ledger.protect` does ``usage_daily``, on every boot.
"""

from __future__ import annotations

from typing import Any

TEAM_SCHEMA = """
-- Who answers for a source (`services/source_owners.py`). A row, not a field
-- on the source's config: a config field would change every source's dump
-- and so every source's fingerprint.
CREATE TABLE IF NOT EXISTS source_owners (
  source_name TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  assigned_by TEXT,
  assigned_at TEXT NOT NULL
);

-- A watched question's answer someone vouched for (`services/verification.py`).
-- It lapses to `needs_recheck` when the answer changes; it is never an
-- access rule.
CREATE TABLE IF NOT EXISTS answer_verifications (
  artifact_id TEXT PRIMARY KEY,
  verified_by TEXT NOT NULL,
  verified_at TEXT NOT NULL,
  until_at TEXT,
  state TEXT NOT NULL,
  answer_version INTEGER NOT NULL DEFAULT 0,
  lapsed_at TEXT,
  reason TEXT
);

-- Every change that matters, region-wide (`services/audit.py`). Written with
-- one insert and never read back by a writer; append-only in the database.
CREATE TABLE IF NOT EXISTS audit_events (
  id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  actor TEXT,
  auth_method TEXT,
  via TEXT,
  action TEXT NOT NULL,
  entity_type TEXT NOT NULL,
  entity_id TEXT,
  knowledge_base TEXT,
  details_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_events_created ON audit_events(created_at);
CREATE INDEX IF NOT EXISTS idx_audit_events_action ON audit_events(action, created_at);
"""

#: The newest column of each table, for `_migrate_postgres`'s `required` map.
REQUIRED_COLUMNS = {
    "source_owners": "assigned_at",
    "answer_verifications": "reason",
    "audit_events": "details_json",
}

APPEND_ONLY = "audit_events is append-only"
_PG_FUNCTION = f"""CREATE OR REPLACE FUNCTION pheasant_audit_events_append_only() RETURNS trigger
LANGUAGE plpgsql AS $fn$
BEGIN
  RAISE EXCEPTION '{APPEND_ONLY}';
END
$fn$"""
_PG_TRIGGERS = {
    "audit_events_append_only": (
        "CREATE OR REPLACE TRIGGER audit_events_append_only BEFORE UPDATE OR DELETE "
        "ON audit_events FOR EACH ROW EXECUTE FUNCTION pheasant_audit_events_append_only()"
    ),
    "audit_events_no_truncate": (
        "CREATE OR REPLACE TRIGGER audit_events_no_truncate BEFORE TRUNCATE "
        "ON audit_events FOR EACH STATEMENT EXECUTE FUNCTION pheasant_audit_events_append_only()"
    ),
}


def protect(store: Any) -> None:
    """Make ``audit_events`` append-only. Idempotent; every boot, like the usage ledger.

    Checked rather than marked done, so a trigger somebody dropped comes back
    on the next start.
    """

    if not store.backend.table_columns("audit_events"):
        return
    present = {
        str(row["tgname"])
        for row in store.rows(
            "SELECT t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "WHERE c.relname = 'audit_events' AND NOT t.tgisinternal",
            (),
        )
    }
    if set(_PG_TRIGGERS) <= present:
        return
    store.conn.execute(_PG_FUNCTION)
    for statement in _PG_TRIGGERS.values():
        store.conn.execute(statement)
    store.conn.commit()
