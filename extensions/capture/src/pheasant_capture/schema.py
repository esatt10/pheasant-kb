_REVISION_1 = """
CREATE TABLE IF NOT EXISTS capture_items (
  capture_id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  relative_path TEXT NOT NULL,
  principal TEXT NOT NULL,
  origin TEXT NOT NULL,
  url TEXT NOT NULL,
  url_norm TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  idempotency_key TEXT NOT NULL,
  receipt_id TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  version BIGINT NOT NULL DEFAULT 1,
  highlights BIGINT NOT NULL DEFAULT 0,
  visibility_json TEXT,
  captured_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_capture_items_principal
  ON capture_items(principal, updated_at);
CREATE INDEX IF NOT EXISTS idx_capture_items_url ON capture_items(principal, url_norm);
CREATE TABLE IF NOT EXISTS capture_versions (
  capture_id TEXT NOT NULL,
  version BIGINT NOT NULL,
  source_id TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  saved_at TEXT NOT NULL,
  PRIMARY KEY (capture_id, version)
);
CREATE TABLE IF NOT EXISTS capture_highlights (
  capture_id TEXT NOT NULL,
  seq BIGINT NOT NULL,
  source_id TEXT NOT NULL,
  exact TEXT NOT NULL,
  prefix TEXT NOT NULL DEFAULT '',
  suffix TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (capture_id, seq)
);
CREATE TABLE IF NOT EXISTS capture_events (
  kb_id TEXT NOT NULL,
  principal TEXT NOT NULL,
  origin TEXT NOT NULL,
  at DOUBLE PRECISION NOT NULL,
  ok BIGINT NOT NULL,
  duration_ms DOUBLE PRECISION NOT NULL,
  error_code TEXT
);
CREATE INDEX IF NOT EXISTS idx_capture_events_at ON capture_events(at)
"""

_REVISION_2 = """
CREATE TABLE IF NOT EXISTS trail_events (
  event_id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  source_id TEXT NOT NULL DEFAULT '__trail__',
  principal TEXT NOT NULL,
  private_owner TEXT,
  origin TEXT NOT NULL,
  client_key TEXT NOT NULL,
  url TEXT NOT NULL,
  url_norm TEXT NOT NULL,
  host TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL DEFAULT '',
  text_hash TEXT NOT NULL DEFAULT '',
  agent TEXT,
  task TEXT,
  company_id TEXT,
  session_id TEXT NOT NULL,
  at DOUBLE PRECISION NOT NULL,
  last_read_at DOUBLE PRECISION NOT NULL,
  reads BIGINT NOT NULL DEFAULT 1,
  dwell_ms DOUBLE PRECISION NOT NULL DEFAULT 0,
  signals_json TEXT NOT NULL DEFAULT '{}',
  score DOUBLE PRECISION NOT NULL DEFAULT 0,
  decision TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  capture_id TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_trail_events_client
  ON trail_events(principal, origin, client_key);
CREATE INDEX IF NOT EXISTS idx_trail_events_principal ON trail_events(principal, at);
CREATE INDEX IF NOT EXISTS idx_trail_events_url ON trail_events(principal, url_norm);
CREATE TABLE IF NOT EXISTS trail_sessions (
  session_id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  source_id TEXT NOT NULL DEFAULT '__trail__',
  principal TEXT NOT NULL,
  private_owner TEXT,
  folder TEXT NOT NULL,
  topic_json TEXT NOT NULL DEFAULT '[]',
  started_at DOUBLE PRECISION NOT NULL,
  ended_at DOUBLE PRECISION NOT NULL,
  events BIGINT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_trail_sessions_principal ON trail_sessions(principal, ended_at);
CREATE TABLE IF NOT EXISTS trail_settings (
  principal TEXT PRIMARY KEY,
  source_id TEXT NOT NULL DEFAULT '__trail__',
  private_owner TEXT,
  settings_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
)
"""

PRIVATE_TABLES = {
    "capture_items": "source_id",
    "capture_versions": "source_id",
    "capture_highlights": "source_id",
    "trail_events": "source_id",
    "trail_sessions": "source_id",
    "trail_settings": "source_id",
    "browser_jobs": "source_id",
    "rescued_pages": "source_id",
}


def _statements(text: str) -> tuple[str, ...]:
    return tuple(s.strip() for s in text.split(";") if s.strip())


_REVISION_3 = (
    "ALTER TABLE trail_events ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'visit'",
    "ALTER TABLE trail_events ADD COLUMN IF NOT EXISTS tool TEXT",
    "ALTER TABLE trail_events ADD COLUMN IF NOT EXISTS query_text TEXT",
    "ALTER TABLE trail_events ADD COLUMN IF NOT EXISTS query_norm TEXT",
    "ALTER TABLE trail_events ADD COLUMN IF NOT EXISTS repo TEXT",
    "ALTER TABLE trail_events ADD COLUMN IF NOT EXISTS results_json TEXT",
    "ALTER TABLE trail_events ADD COLUMN IF NOT EXISTS prompt TEXT",
    "UPDATE trail_events SET kind = CASE origin WHEN 'folder' THEN 'file'"
    " WHEN 'agent' THEN 'agent_read' WHEN 'mcp' THEN 'agent_read' ELSE 'visit' END",
    "CREATE INDEX IF NOT EXISTS idx_trail_events_query ON trail_events(principal, query_norm)"
    " WHERE query_norm IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_trail_events_kind ON trail_events(principal, kind, at)",
    "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_textsearch') THEN"
    " EXECUTE 'CREATE INDEX IF NOT EXISTS idx_trail_events_query_bm25 ON trail_events"
    " USING bm25 (query_text) WITH (text_config=''simple'')'; END IF; END $$",
)

_REVISION_4 = """
CREATE TABLE IF NOT EXISTS browser_jobs (
  job_id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  site TEXT NOT NULL,
  pages_json TEXT NOT NULL,
  status TEXT NOT NULL,
  event_id TEXT NOT NULL,
  every_sync BIGINT NOT NULL DEFAULT 0,
  opened_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  closed_at TEXT,
  read_by TEXT,
  read_by_name TEXT,
  pages_read BIGINT NOT NULL DEFAULT 0,
  read_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_browser_jobs_open ON browser_jobs(status, kb_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_browser_jobs_site_open
  ON browser_jobs(source_id, site) WHERE status = 'open';
CREATE TABLE IF NOT EXISTS browser_job_tokens (
  token_hash TEXT PRIMARY KEY,
  job_id TEXT NOT NULL,
  principal TEXT NOT NULL,
  urls_json TEXT NOT NULL,
  issued_at DOUBLE PRECISION NOT NULL,
  expires_at DOUBLE PRECISION NOT NULL,
  used_at DOUBLE PRECISION
);
CREATE TABLE IF NOT EXISTS rescued_pages (
  source_id TEXT NOT NULL,
  url TEXT NOT NULL,
  content TEXT NOT NULL,
  mime_type TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  job_id TEXT NOT NULL,
  job_pages BIGINT NOT NULL DEFAULT 0,
  principal TEXT NOT NULL,
  rescued_by TEXT NOT NULL DEFAULT '',
  rescued_at TEXT NOT NULL,
  PRIMARY KEY (source_id, url)
)
"""

_REVISION_5 = (
    "ALTER TABLE browser_jobs ADD COLUMN IF NOT EXISTS closed_by TEXT",
    "CREATE INDEX IF NOT EXISTS idx_browser_jobs_source ON browser_jobs(source_id, status)",
)

from pheasant_capture.ai_history.tables import PRIVATE, STATEMENTS  # noqa: E402

MIGRATIONS = (
    _statements(_REVISION_1),
    _statements(_REVISION_2),
    _REVISION_3,
    _statements(_REVISION_4),
    _REVISION_5,
    STATEMENTS,
)
PRIVATE_TABLES.update(PRIVATE)
