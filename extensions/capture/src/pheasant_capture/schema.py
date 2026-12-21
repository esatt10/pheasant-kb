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

PRIVATE_TABLES = {
    "capture_items": "source_id",
    "capture_versions": "source_id",
    "capture_highlights": "source_id",
}


def _statements(text: str) -> tuple[str, ...]:
    return tuple(s.strip() for s in text.split(";") if s.strip())


MIGRATIONS = (_statements(_REVISION_1),)
