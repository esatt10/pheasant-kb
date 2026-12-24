from __future__ import annotations

SERVED_SCHEMA = """
-- One agreement to answer another company's, or one colleague's, questions.
CREATE TABLE IF NOT EXISTS served_grants (
  grant_id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  workspace_id TEXT NOT NULL,
  composed INTEGER NOT NULL DEFAULT 0,
  name TEXT NOT NULL,
  sources_json TEXT NOT NULL,
  mode TEXT NOT NULL,
  limits_json TEXT NOT NULL,
  status TEXT NOT NULL,
  ends_at TEXT,
  owner TEXT,
  owner_json TEXT NOT NULL,
  person TEXT,
  company TEXT,
  company_name TEXT,
  company_tenant TEXT,
  invite_hash TEXT,
  invite_expires TEXT,
  salt TEXT NOT NULL,
  keep_words INTEGER NOT NULL DEFAULT 0,
  created_by TEXT,
  created_at TEXT NOT NULL,
  accepted_by TEXT,
  accepted_at TEXT,
  confirmed_by TEXT,
  confirmed_at TEXT,
  ended_by TEXT,
  ended_at TEXT,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_served_grants_kb ON served_grants(kb_id, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_served_grants_invite ON served_grants(invite_hash);
-- The name a served knowledge base has where it is asked from.
CREATE TABLE IF NOT EXISTS served_links (
  name TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  grant_id TEXT NOT NULL,
  person TEXT,
  in_workspace_search INTEGER NOT NULL DEFAULT 0,
  keep_words INTEGER NOT NULL DEFAULT 0,
  accepted_by TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_served_links_grant ON served_links(grant_id);
-- A citation ticket: it opens one passage, inside one grant.
CREATE TABLE IF NOT EXISTS served_tickets (
  ticket TEXT PRIMARY KEY,
  grant_id TEXT NOT NULL,
  chunk_id TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_served_tickets_chunk ON served_tickets(grant_id, chunk_id);
-- Which passages of one part one company has received, for the 30-day limit.
CREATE TABLE IF NOT EXISTS served_releases (
  company TEXT NOT NULL,
  part_kb TEXT NOT NULL,
  passage TEXT NOT NULL,
  released_at TEXT NOT NULL,
  PRIMARY KEY (company, part_kb, passage)
);
-- When the owner was told that a company is close to that limit.
CREATE TABLE IF NOT EXISTS served_warnings (
  company TEXT NOT NULL,
  part_kb TEXT NOT NULL,
  told_at TEXT NOT NULL,
  PRIMARY KEY (company, part_kb)
);
-- Questions per company, part and minute, shared by every replica.
CREATE TABLE IF NOT EXISTS served_minutes (
  company TEXT NOT NULL,
  part_kb TEXT NOT NULL,
  minute TEXT NOT NULL,
  asked INTEGER NOT NULL,
  PRIMARY KEY (company, part_kb, minute)
);
-- One row per question and side. The words are kept only when both sides agree.
CREATE TABLE IF NOT EXISTS served_crossings (
  crossing_id TEXT NOT NULL,
  side TEXT NOT NULL,
  workspace_id TEXT NOT NULL,
  grant_id TEXT NOT NULL,
  who TEXT NOT NULL,
  operation TEXT NOT NULL,
  outcome TEXT NOT NULL,
  passages INTEGER NOT NULL,
  bytes INTEGER NOT NULL,
  question_hash TEXT,
  question TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (crossing_id, side)
);
CREATE INDEX IF NOT EXISTS idx_served_crossings_grant
  ON served_crossings(grant_id, side, created_at);
"""

REQUIRED_COLUMNS = {
    "served_grants": "updated_at",
    "served_links": "updated_at",
    "served_tickets": "chunk_id",
    "served_releases": "released_at",
    "served_warnings": "told_at",
    "served_minutes": "asked",
    "served_crossings": "question",
}
