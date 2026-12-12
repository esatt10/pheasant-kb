"""The tables behind watched questions and the change feed, as DDL.

Kept beside the code that owns them (`services/watches.py`,
`sync/change_feed.py`) the way `access_grants.py` and `usage_ledger.py` keep
theirs, and appended to :data:`pheasant.persistence.schema.CORE_SCHEMA`, so
they are core tables in every other sense: created with the rest, named in
`StateStore`'s ``required`` map so an upgraded Postgres region gets them.
"""

from __future__ import annotations

WATCH_SCHEMA = """\
-- Watched questions (services/watches.py). One row per watcher of a question
-- artifact; the question itself is a saved_artifacts row of kind 'question'.
CREATE TABLE IF NOT EXISTS artifact_watchers (
  kb_id TEXT NOT NULL,
  artifact_id TEXT NOT NULL,
  principal TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'active',
  pause_reason TEXT,
  last_seen_version INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, artifact_id, principal)
);
CREATE INDEX IF NOT EXISTS idx_artifact_watchers_principal
  ON artifact_watchers(kb_id, principal);
-- What changed between two answers of one watched question. Kept with the
-- question (deleted with it), so the history is the question's own.
CREATE TABLE IF NOT EXISTS watch_changes (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  artifact_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  trigger TEXT,
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_watch_changes_artifact
  ON watch_changes(kb_id, artifact_id, version);
-- A notice to one watcher that a watched artifact left (or came back). The
-- question text is copied in, so a notice outlives the artifact it is about.
CREATE TABLE IF NOT EXISTS watch_notices (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  principal TEXT NOT NULL,
  artifact_id TEXT NOT NULL,
  question TEXT,
  title TEXT,
  reason TEXT NOT NULL,
  actor TEXT,
  batch_id TEXT,
  last_answer TEXT,
  restorable INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  read_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_watch_notices_principal
  ON watch_notices(kb_id, principal, created_at);
-- How far each consumer of the change feed (sync/change_feed.py) has read
-- sync_events: a (finished_at, id) position, so a restart resumes there.
CREATE TABLE IF NOT EXISTS change_cursors (
  consumer TEXT NOT NULL,
  kb_id TEXT NOT NULL,
  position_at TEXT NOT NULL,
  position_id TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (consumer, kb_id)
);
-- The change feed reads every source's events in (finished_at, id) order.
CREATE INDEX IF NOT EXISTS idx_sync_events_finished ON sync_events(finished_at, id);
"""
