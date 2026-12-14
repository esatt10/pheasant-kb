"""DDL for Team ready: source owners, verified answers, stewardship and the audit trail.

Kept beside `live_schema` rather than in `schema.py`, which the module ratchet
wants split; it joins ``CORE_SCHEMA`` there, and ``REQUIRED_COLUMNS`` joins
`_migrate_postgres`'s map so an upgraded region gets the tables (CLAUDE.md §6,
the first trap). :func:`protect` makes ``audit_events`` and
``document_contributions`` append-only the way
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

-- Where a document came from and who answers for it (`sync/provenance.py`).
-- One row a document; ``added_*`` is written once and kept, the rest follow
-- the latest sync. ``origin_json`` is what the system of origin says (owners,
-- creator, last editor, address, commit); it attributes, it grants nothing.
CREATE TABLE IF NOT EXISTS document_stewardship (
  source_name TEXT NOT NULL,
  relative_path TEXT NOT NULL,
  knowledge_base TEXT NOT NULL,
  artifact_id TEXT NOT NULL,
  added_by TEXT,
  added_via TEXT,
  added_at TEXT NOT NULL,
  last_synced_by TEXT,
  last_synced_via TEXT,
  last_synced_at TEXT NOT NULL,
  content_sha256 TEXT,
  origin_owner TEXT,
  origin_url TEXT,
  origin_json TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (source_name, relative_path)
);
CREATE INDEX IF NOT EXISTS idx_document_stewardship_owner
  ON document_stewardship(source_name, origin_owner);

-- What each person (or the region) did to a document. The id is a digest of
-- what the row says, so recording one fact twice is one row; append-only.
CREATE TABLE IF NOT EXISTS document_contributions (
  id TEXT PRIMARY KEY,
  knowledge_base TEXT NOT NULL,
  source_name TEXT NOT NULL,
  relative_path TEXT NOT NULL,
  artifact_id TEXT,
  content_sha256 TEXT,
  action TEXT NOT NULL,
  actor TEXT,
  via TEXT,
  at TEXT NOT NULL,
  details_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_document_contributions_document
  ON document_contributions(source_name, relative_path, at);

-- Who the origin metadata says looks after a source or document: a
-- suggestion until the source's owner or an Admin confirms or dismisses it.
CREATE TABLE IF NOT EXISTS steward_suggestions (
  id TEXT PRIMARY KEY,
  knowledge_base TEXT NOT NULL,
  scope_kind TEXT NOT NULL,
  scope TEXT NOT NULL,
  steward TEXT NOT NULL,
  basis TEXT NOT NULL,
  confidence REAL NOT NULL,
  status TEXT NOT NULL,
  suggested_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  decided_by TEXT,
  decided_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_steward_suggestions_scope
  ON steward_suggestions(scope_kind, scope, status);
"""

#: The newest column of each table, for `_migrate_postgres`'s `required` map.
REQUIRED_COLUMNS = {
    "source_owners": "assigned_at",
    "answer_verifications": "reason",
    "audit_events": "details_json",
    "document_stewardship": "updated_at",
    "document_contributions": "details_json",
    "steward_suggestions": "decided_at",
}

APPEND_ONLY = "audit_events is append-only"
#: Each append-only table and the message its trigger raises.
_APPEND_ONLY_TABLES = {
    "audit_events": APPEND_ONLY,
    "document_contributions": "document_contributions is append-only",
}


def _function(table: str) -> str:
    return f"""CREATE OR REPLACE FUNCTION pheasant_{table}_append_only() RETURNS trigger
LANGUAGE plpgsql AS $fn$
BEGIN
  RAISE EXCEPTION '{_APPEND_ONLY_TABLES[table]}';
END
$fn$"""


def _triggers(table: str) -> dict[str, str]:
    function = f"pheasant_{table}_append_only()"
    return {
        f"{table}_append_only": (
            f"CREATE OR REPLACE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE "
            f"ON {table} FOR EACH ROW EXECUTE FUNCTION {function}"
        ),
        f"{table}_no_truncate": (
            f"CREATE OR REPLACE TRIGGER {table}_no_truncate BEFORE TRUNCATE "
            f"ON {table} FOR EACH STATEMENT EXECUTE FUNCTION {function}"
        ),
    }


def protect(store: Any) -> None:
    """Make the append-only tables so. Idempotent; every boot, like the usage ledger.

    Checked rather than marked done, so a trigger somebody dropped comes back
    on the next start.
    """

    for table in _APPEND_ONLY_TABLES:
        if not store.backend.table_columns(table):
            continue
        present = {
            str(row["tgname"])
            for row in store.rows(
                "SELECT t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                "WHERE c.relname = ? AND NOT t.tgisinternal",
                (table,),
            )
        }
        triggers = _triggers(table)
        if set(triggers) <= present:
            continue
        store.conn.execute(_function(table))
        for statement in triggers.values():
            store.conn.execute(statement)
        store.conn.commit()
