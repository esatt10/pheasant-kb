"""PostgreSQL schema for durable question companions."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS question_companion_budget_batches (
  request_id TEXT PRIMARY KEY,
  dimensions_hash TEXT NOT NULL,
  status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS question_companion_budgets (
  scope TEXT PRIMARY KEY,
  used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS question_companion_budget_reservations (
  request_id TEXT PRIMARY KEY,
  scope TEXT NOT NULL,
  units INTEGER NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS question_companion_conflicts (
  artifact_id TEXT NOT NULL,
  revision TEXT NOT NULL,
  question_id TEXT NOT NULL,
  PRIMARY KEY (artifact_id, revision, question_id)
);
CREATE TABLE IF NOT EXISTS question_companion_progress (
  artifact_id TEXT PRIMARY KEY,
  revision TEXT NOT NULL,
  chunk_offset INTEGER NOT NULL,
  max_questions INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS question_companion_cursor (
  id TEXT PRIMARY KEY,
  position TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS question_companion_lineages (
  artifact_id TEXT PRIMARY KEY,
  lineage_id TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS question_companion_history (
  event_id TEXT PRIMARY KEY,
  artifact_id TEXT NOT NULL,
  lineage_id TEXT NOT NULL,
  question_id TEXT NOT NULL,
  event_type TEXT NOT NULL,
  source_revision TEXT NOT NULL,
  answer_revision TEXT NOT NULL,
  evidence_revision TEXT NOT NULL,
  label_revision TEXT NOT NULL,
  policy_version TEXT NOT NULL,
  observed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_question_companion_history_artifact
  ON question_companion_history(artifact_id, observed_at, event_id);
CREATE TABLE IF NOT EXISTS question_companion_jobs (
  id TEXT PRIMARY KEY,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  idempotency_key TEXT NOT NULL,
  targets_json TEXT NOT NULL,
  status TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(actor, idempotency_key)
);
CREATE TABLE IF NOT EXISTS question_routes (
  artifact_id TEXT NOT NULL,
  revision TEXT NOT NULL,
  question_id TEXT NOT NULL,
  chunk_id TEXT NOT NULL,
  question TEXT NOT NULL,
  search_vector tsvector GENERATED ALWAYS AS (to_tsvector('simple', question)) STORED,
  PRIMARY KEY (artifact_id, question_id, chunk_id)
);
CREATE INDEX IF NOT EXISTS idx_question_routes_search ON question_routes USING GIN(search_vector);
CREATE TABLE IF NOT EXISTS question_companions (
  artifact_id TEXT PRIMARY KEY,
  content_hash TEXT NOT NULL,
  path TEXT NOT NULL,
  chunk_digest TEXT NOT NULL,
  policy_version TEXT NOT NULL,
  revision TEXT NOT NULL,
  status TEXT NOT NULL,
  questions_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
"""
REQUIRED_COLUMNS = {
    "question_companions": "policy_version",
    "question_companion_budget_batches": "dimensions_hash",
    "question_companion_budgets": "used",
    "question_companion_budget_reservations": "units",
    "question_companion_conflicts": "question_id",
    "question_companion_progress": "chunk_offset",
    "question_companion_cursor": "position",
    "question_companion_lineages": "lineage_id",
    "question_companion_history": "event_type",
    "question_companion_jobs": "targets_json",
    "question_routes": "search_vector",
}
