"""Additive GTM storage. Existing tables retain their names and rows."""

MIGRATIONS = (
    tuple(
        statement.strip()
        for statement in """
CREATE TABLE IF NOT EXISTS gtm_runs (
  kb_id TEXT NOT NULL,
  id TEXT NOT NULL,
  owner TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  lease_token TEXT,
  lease_until TEXT,
  PRIMARY KEY (kb_id, id)
);
CREATE TABLE IF NOT EXISTS gtm_collection_state (
  source_id TEXT PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
  payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gtm_catalog_companies (
  source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
  company_id TEXT NOT NULL,
  settings_json TEXT NOT NULL,
  state_json TEXT NOT NULL DEFAULT '{}',
  refresh_seconds INTEGER NOT NULL,
  checked_at DOUBLE PRECISION,
  requested_at DOUBLE PRECISION,
  revision TEXT,
  PRIMARY KEY (source_id, company_id)
);
CREATE TABLE IF NOT EXISTS gtm_catalog_publications (
  source_id TEXT NOT NULL,
  company_id TEXT NOT NULL,
  revision TEXT NOT NULL,
  profile_json TEXT NOT NULL,
  markdown TEXT NOT NULL,
  evidence_json TEXT NOT NULL,
  PRIMARY KEY (source_id, company_id, revision),
  FOREIGN KEY (source_id, company_id) REFERENCES gtm_catalog_companies(source_id, company_id)
    ON DELETE CASCADE
);
""".split(";")
        if statement.strip()
    ),
    # Point-in-time page evidence (pheasant_gtm.observations): one row per
    # admitted page version, kept after the page changes or disappears.
    tuple(
        statement.strip()
        for statement in """
CREATE TABLE IF NOT EXISTS gtm_observations (
  source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
  company_id TEXT NOT NULL,
  url TEXT NOT NULL,
  content_sha256 TEXT NOT NULL,
  kind TEXT,
  title TEXT,
  published TEXT,
  expires TEXT,
  job_id TEXT,
  text TEXT NOT NULL,
  first_seen DOUBLE PRECISION NOT NULL,
  last_seen DOUBLE PRECISION NOT NULL,
  checked_at DOUBLE PRECISION NOT NULL,
  status TEXT NOT NULL,
  ended_at DOUBLE PRECISION,
  end_reason TEXT,
  PRIMARY KEY (source_id, company_id, url, content_sha256)
);
CREATE INDEX IF NOT EXISTS idx_gtm_observations_status
  ON gtm_observations (source_id, status, company_id)
""".split(";")
        if statement.strip()
    ),
    # A company with no refresh interval is researched only when asked
    # (registration, a refresh request, or a full sync). Existing rows keep
    # the interval they were registered with.
    ("ALTER TABLE gtm_catalog_companies ALTER COLUMN refresh_seconds DROP NOT NULL",),
    # Each description question's search wording, embedded once per embedding
    # space and reused for every company (`native_description.seed_vectors`).
    (
        """
CREATE TABLE IF NOT EXISTS gtm_query_vectors (
  space TEXT NOT NULL,
  query TEXT NOT NULL,
  vector_json TEXT NOT NULL,
  PRIMARY KEY (space, query)
)""",
    ),
    # What each catalog company's research and descriptions cost, by UTC day,
    # priced by the region's meter. Additive, so a sync child and the follow-up
    # pass both land; read only by the operator (`telemetry.overview`).
    (
        """
CREATE TABLE IF NOT EXISTS gtm_catalog_costs (
  source_id TEXT NOT NULL,
  company_id TEXT NOT NULL,
  day TEXT NOT NULL,
  kind TEXT NOT NULL,
  micros BIGINT NOT NULL DEFAULT 0,
  model_calls BIGINT NOT NULL DEFAULT 0,
  unpriced_calls BIGINT NOT NULL DEFAULT 0,
  PRIMARY KEY (source_id, company_id, day, kind)
)""",
    ),
    ("ALTER TABLE gtm_catalog_companies ADD COLUMN IF NOT EXISTS removed_at DOUBLE PRECISION",),
    # What catalog research is doing now (`catalog_activity`): each company's
    # latest research, the pass it belongs to, and a stop asked for.
    (
        """
CREATE TABLE IF NOT EXISTS gtm_catalog_activity (
  source_id TEXT NOT NULL,
  company_id TEXT NOT NULL,
  started_at DOUBLE PRECISION NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL,
  ended_at DOUBLE PRECISION,
  outcome TEXT,
  runner TEXT NOT NULL,
  activity_json TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY (source_id, company_id)
)""",
        """
CREATE TABLE IF NOT EXISTS gtm_catalog_passes (
  source_id TEXT PRIMARY KEY,
  started_at DOUBLE PRECISION NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL,
  ended_at DOUBLE PRECISION,
  stop_requested_at DOUBLE PRECISION,
  stop_requested_by TEXT,
  runner TEXT NOT NULL,
  planned_json TEXT NOT NULL DEFAULT '[]'
)""",
    ),
)
