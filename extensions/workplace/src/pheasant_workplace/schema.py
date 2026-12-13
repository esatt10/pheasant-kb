"""Workplace storage. Every table is ``workplace_``-prefixed and created additively.

A *binding* says which knowledge base and sources one chat channel answers
from. A *link* says which pheasant identity a chat account speaks as; it is
made only by that person, signed in to pheasant, claiming a one-time code the
bot sent them privately, so nobody can link an account by matching a name.
``workplace_events`` is the record that each platform delivery was seen once
(platforms retry), and ``workplace_deliveries`` that each notice was claimed
once before it was sent, so a notice reaches a destination at most once even
with several replicas polling.
"""

_TABLES = """
CREATE TABLE IF NOT EXISTS workplace_bindings (
  kb_id TEXT NOT NULL,
  platform TEXT NOT NULL,
  channel_id TEXT NOT NULL,
  label TEXT NOT NULL DEFAULT '',
  knowledge_base TEXT,
  sources_json TEXT NOT NULL DEFAULT '[]',
  save_source TEXT,
  created_by TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, platform, channel_id)
);
CREATE TABLE IF NOT EXISTS workplace_links (
  kb_id TEXT NOT NULL,
  platform TEXT NOT NULL,
  team_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  user_name TEXT NOT NULL DEFAULT '',
  principal TEXT NOT NULL,
  identity_json TEXT NOT NULL,
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, platform, team_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_workplace_links_principal
  ON workplace_links(kb_id, principal);
CREATE TABLE IF NOT EXISTS workplace_link_codes (
  code_hash TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  platform TEXT NOT NULL,
  team_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  user_name TEXT NOT NULL DEFAULT '',
  expires_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS workplace_events (
  kb_id TEXT NOT NULL,
  platform TEXT NOT NULL,
  event_id TEXT NOT NULL,
  received_at DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (kb_id, platform, event_id)
);
CREATE TABLE IF NOT EXISTS workplace_turns (
  kb_id TEXT NOT NULL,
  platform TEXT NOT NULL,
  thread_key TEXT NOT NULL,
  seq BIGINT NOT NULL,
  principal TEXT NOT NULL,
  question TEXT NOT NULL,
  answer TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, platform, thread_key, seq)
);
CREATE TABLE IF NOT EXISTS workplace_conversations (
  kb_id TEXT NOT NULL,
  platform TEXT NOT NULL,
  team_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  service_url TEXT NOT NULL,
  conversation_id TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, platform, team_id, user_id)
);
CREATE TABLE IF NOT EXISTS workplace_delivery (
  kb_id TEXT NOT NULL,
  principal TEXT NOT NULL,
  platform TEXT NOT NULL,
  team_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  kinds_json TEXT NOT NULL,
  quiet_start TEXT,
  quiet_end TEXT,
  tz TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, principal, platform)
);
CREATE TABLE IF NOT EXISTS workplace_deliveries (
  kb_id TEXT NOT NULL,
  notice_key TEXT NOT NULL,
  principal TEXT NOT NULL,
  platform TEXT NOT NULL,
  kind TEXT NOT NULL,
  text TEXT NOT NULL,
  status TEXT NOT NULL,
  error TEXT,
  created_at TEXT NOT NULL,
  delivered_at TEXT,
  PRIMARY KEY (kb_id, notice_key, platform)
);
CREATE INDEX IF NOT EXISTS idx_workplace_deliveries_status
  ON workplace_deliveries(kb_id, status);
CREATE TABLE IF NOT EXISTS workplace_cursors (
  kb_id TEXT NOT NULL,
  feed TEXT NOT NULL,
  position TEXT NOT NULL,
  PRIMARY KEY (kb_id, feed)
)
"""


def _statements(text: str) -> tuple[str, ...]:
    return tuple(s.strip() for s in text.split(";") if s.strip())


MIGRATIONS = (_statements(_TABLES),)
