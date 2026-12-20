from __future__ import annotations

SOURCE_GUIDES_SCHEMA = """
-- A source's guide (`services/source_guides.py`): headings, entities and
-- starter questions, rebuilt when `generation` moves. Never indexed or cited.
CREATE TABLE IF NOT EXISTS source_guides (
  kb_id TEXT NOT NULL,
  source_name TEXT NOT NULL,
  generation TEXT NOT NULL,
  built_at TEXT NOT NULL,
  guide_json TEXT NOT NULL,
  PRIMARY KEY (kb_id, source_name)
);
"""
