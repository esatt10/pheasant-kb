"""Durable metadata for private fluid compositions."""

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
"""


def initialize(state):
    with state.backend.conn as conn:
        # Parallel first visits can otherwise race on PostgreSQL's type catalog,
        # even for CREATE TABLE IF NOT EXISTS.
        lock(conn)
        conn.executescript(SCHEMA)


def lock(conn):
    # Serialize metadata operations across replicas, including initially absent heads.
    conn.execute("SELECT pg_advisory_xact_lock(721119860)")
