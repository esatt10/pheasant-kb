"""Private board history and ephemeral task metadata."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS fluid_boards (
 owner TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
 snapshot TEXT NOT NULL, PRIMARY KEY(owner,id)
);
CREATE TABLE IF NOT EXISTS fluid_board_revisions (
 owner TEXT NOT NULL, board_id TEXT NOT NULL, revision INTEGER NOT NULL,
 snapshot TEXT NOT NULL, PRIMARY KEY(owner,board_id,revision)
);
CREATE TABLE IF NOT EXISTS fluid_board_operations (
 owner TEXT NOT NULL, board_id TEXT NOT NULL, operation_id TEXT NOT NULL,
 request TEXT NOT NULL, before_snapshot TEXT NOT NULL, result_revision INTEGER NOT NULL,
 PRIMARY KEY(owner,board_id,operation_id)
);
CREATE TABLE IF NOT EXISTS fluid_tasks (
 owner TEXT NOT NULL, id TEXT NOT NULL, composition_id TEXT NOT NULL,
 generation INTEGER NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
 expires_at TEXT NOT NULL, scope_json TEXT NOT NULL, PRIMARY KEY(owner,id)
);
ALTER TABLE fluid_tasks ADD COLUMN IF NOT EXISTS spec_json TEXT;
"""


def initialize(state):
    with state.backend.conn as conn:
        conn.executescript(SCHEMA)
