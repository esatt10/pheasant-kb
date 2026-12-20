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
CREATE TABLE IF NOT EXISTS fluid_task_promotions (
 owner TEXT NOT NULL, task_id TEXT NOT NULL, promotion_id TEXT NOT NULL,
 generation INTEGER NOT NULL, target_id TEXT NOT NULL, expression TEXT NOT NULL,
 preview_token TEXT NOT NULL, operation_id TEXT NOT NULL, applied INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(owner,task_id,promotion_id)
);
CREATE TABLE IF NOT EXISTS fluid_board_proposals (
 owner TEXT NOT NULL, board_id TEXT NOT NULL, proposal_id TEXT NOT NULL,
 proposer TEXT NOT NULL, summary TEXT NOT NULL, actions_json TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL,
 PRIMARY KEY(owner,board_id,proposal_id)
);
CREATE TABLE IF NOT EXISTS fluid_board_history_cursor (
 owner TEXT NOT NULL, board_id TEXT NOT NULL,
 undo_stack_json TEXT NOT NULL DEFAULT '[]',
 redo_stack_json TEXT NOT NULL DEFAULT '[]',
 PRIMARY KEY(owner,board_id)
);
"""


def initialize(state):
    with state.backend.conn as conn:
        conn.executescript(SCHEMA)
