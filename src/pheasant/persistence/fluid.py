from pheasant.persistence import fluid_schema

SCHEMA = """
CREATE TABLE IF NOT EXISTS builder_canvases (
  owner TEXT NOT NULL, kind TEXT NOT NULL, kb TEXT NOT NULL,
  revision INTEGER NOT NULL, layout TEXT NOT NULL, PRIMARY KEY(owner, kind, kb)
);
CREATE TABLE IF NOT EXISTS fluid_heads (
  owner TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
  expression TEXT NOT NULL, PRIMARY KEY(owner, id)
);
CREATE TABLE IF NOT EXISTS fluid_operations (
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, idem TEXT NOT NULL,
  request TEXT NOT NULL, expected TEXT NOT NULL, before_json TEXT NOT NULL,
  preview TEXT, applied INTEGER NOT NULL DEFAULT 0,
  UNIQUE(owner, idem)
);
CREATE TABLE IF NOT EXISTS composed_storage (
  owner TEXT NOT NULL, id TEXT NOT NULL, kb_id TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL, PRIMARY KEY(owner, id)
);
"""


def initialize(state):
    fluid_schema.ensure(state, "fluid", SCHEMA)


def lock(conn, owner=None):
    if owner is None:
        conn.execute("SELECT pg_advisory_xact_lock(721119860)")
        return
    conn.execute("SELECT pg_advisory_xact_lock_shared(721119860)")
    conn.execute("SELECT pg_advisory_xact_lock(721119861, hashtext(?))", (str(owner),))
