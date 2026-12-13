"""The tables behind conflicting sources and answer reuse, as DDL.

Kept beside the code that owns them (`assistant/conflicts.py`,
`services/conflicts.py`, `services/answer_reuse.py`) the way `live_schema.py`
keeps live sources', appended to :data:`pheasant.persistence.schema.CORE_SCHEMA`,
and named in `StateStore`'s ``required`` map through ``REQUIRED_COLUMNS`` so an
upgraded Postgres region gets them (CLAUDE.md §6, the first trap).
"""

from __future__ import annotations

ANSWER_SCHEMA = """
-- One verdict per pair of cited passages (assistant/conflicts.py). Keyed by
-- both passages' text hashes, so a pair is judged once while both are
-- unchanged and an edit to either is a new pair.
CREATE TABLE IF NOT EXISTS evidence_stances (
  kb_id TEXT NOT NULL,
  pair_key TEXT NOT NULL,
  stance TEXT NOT NULL,
  probability REAL NOT NULL DEFAULT 0,
  claim TEXT,
  a_chunk TEXT NOT NULL,
  b_chunk TEXT NOT NULL,
  a_document TEXT,
  b_document TEXT,
  a_source TEXT,
  b_source TEXT,
  a_path TEXT,
  b_path TEXT,
  a_quote TEXT,
  b_quote TEXT,
  model TEXT,
  judged_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, pair_key)
);
CREATE INDEX IF NOT EXISTS idx_evidence_stances_stance
  ON evidence_stances(kb_id, stance, judged_at);
-- What someone decided about a conflict (services/conflicts.py): prefer one
-- side, archive one side, or not a conflict. Permanent for that pair.
CREATE TABLE IF NOT EXISTS conflict_resolutions (
  kb_id TEXT NOT NULL,
  pair_key TEXT NOT NULL,
  action TEXT NOT NULL,
  side TEXT,
  note TEXT,
  resolved_by TEXT,
  resolved_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, pair_key)
);
-- Answers kept for a repeat over the same evidence (services/answer_reuse.py).
-- `sources` is '|a|b|' so a sync of one source drops what cited it.
CREATE TABLE IF NOT EXISTS answer_reuse (
  kb_id TEXT NOT NULL,
  reuse_key TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  sources TEXT NOT NULL DEFAULT '',
  answer_id TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  hits INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, reuse_key)
);
"""

REQUIRED_COLUMNS = {
    "evidence_stances": "b_quote",
    "conflict_resolutions": "resolved_at",
    "answer_reuse": "payload_json",
}
