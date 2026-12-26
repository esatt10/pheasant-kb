from __future__ import annotations

A2A_SCHEMA = """
-- Which knowledge bases answer other agents. No row, or published=0, means none.
CREATE TABLE IF NOT EXISTS a2a_published (
  kb_id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  published INTEGER NOT NULL DEFAULT 0,
  name TEXT,
  description TEXT,
  skills_json TEXT NOT NULL,
  published_by TEXT,
  published_at TEXT,
  updated_at TEXT NOT NULL
);
-- One task another agent started: who asked, its state, its answer and its cost.
CREATE TABLE IF NOT EXISTS a2a_tasks (
  task_id TEXT PRIMARY KEY,
  context_id TEXT NOT NULL,
  endpoint TEXT NOT NULL,
  kb_id TEXT NOT NULL,
  workspace_id TEXT NOT NULL,
  principal TEXT NOT NULL,
  client TEXT,
  binding TEXT NOT NULL,
  message_id TEXT NOT NULL,
  nonce TEXT NOT NULL,
  state TEXT NOT NULL,
  question TEXT NOT NULL,
  task_json TEXT NOT NULL,
  cancel_requested INTEGER NOT NULL DEFAULT 0,
  cost_micros BIGINT,
  tokens BIGINT,
  duration_ms REAL,
  first_event_ms REAL,
  trace_id TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  completed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_a2a_tasks_kb ON a2a_tasks(kb_id, created_at);
CREATE INDEX IF NOT EXISTS idx_a2a_tasks_caller ON a2a_tasks(principal, updated_at);
CREATE INDEX IF NOT EXISTS idx_a2a_tasks_context ON a2a_tasks(context_id, created_at);
-- Every message id a caller used, so the same message is never run twice.
CREATE TABLE IF NOT EXISTS a2a_messages (
  principal TEXT NOT NULL,
  message_id TEXT NOT NULL,
  task_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (principal, message_id)
);
-- The events of a task in the order every subscriber reads them.
CREATE TABLE IF NOT EXISTS a2a_events (
  task_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  event_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (task_id, seq)
);
-- Where a caller asked to be told about a task. Credentials are sealed.
CREATE TABLE IF NOT EXISTS a2a_push (
  task_id TEXT NOT NULL,
  config_id TEXT NOT NULL,
  principal TEXT NOT NULL,
  url TEXT NOT NULL,
  scheme TEXT,
  sealed TEXT,
  delivered_seq INTEGER NOT NULL DEFAULT 0,
  last_outcome TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (task_id, config_id)
);
-- The checked card of an agent this knowledge base may ask.
CREATE TABLE IF NOT EXISTS a2a_cards (
  source_name TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  card_url TEXT NOT NULL,
  card_sha256 TEXT NOT NULL,
  status TEXT NOT NULL,
  agent_name TEXT,
  interface_json TEXT NOT NULL,
  card_json TEXT NOT NULL,
  findings_json TEXT NOT NULL,
  judge_json TEXT NOT NULL,
  decided_by TEXT,
  checked_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
-- What a remote agent replied, and the question it is waiting on.
CREATE TABLE IF NOT EXISTS a2a_replies (
  kb_id TEXT NOT NULL,
  source_name TEXT NOT NULL,
  item_id TEXT NOT NULL,
  principal TEXT,
  agent_name TEXT NOT NULL,
  question TEXT NOT NULL,
  state TEXT NOT NULL,
  title TEXT NOT NULL,
  content TEXT NOT NULL,
  remote_task_id TEXT,
  remote_context_id TEXT,
  replied_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, source_name, item_id)
);
"""

REQUIRED_COLUMNS = {
    "a2a_published": "updated_at",
    "a2a_tasks": "completed_at",
    "a2a_messages": "created_at",
    "a2a_events": "event_json",
    "a2a_push": "last_outcome",
    "a2a_cards": "updated_at",
    "a2a_replies": "replied_at",
}
