from __future__ import annotations

PACK_SCHEMA = """
-- Packs this region exported, newest last. The file lives under /exports.
CREATE TABLE IF NOT EXISTS pack_versions (
  digest TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  name TEXT NOT NULL,
  file TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  signer TEXT NOT NULL,
  encrypted INTEGER NOT NULL DEFAULT 0,
  documents INTEGER NOT NULL,
  passages INTEGER NOT NULL,
  report_json TEXT NOT NULL,
  created_by TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pack_versions_kb ON pack_versions(kb_id, created_at);
-- Whose signature a workspace trusts, decided once by an Admin.
CREATE TABLE IF NOT EXISTS pack_signers (
  workspace_id TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  public_key TEXT NOT NULL,
  publisher TEXT,
  trusted_by TEXT,
  trusted_at TEXT NOT NULL,
  PRIMARY KEY (workspace_id, fingerprint)
);
-- The region's own signing and opening keys, sealed with the vault's key.
CREATE TABLE IF NOT EXISTS pack_keys (
  kind TEXT PRIMARY KEY,
  public_key TEXT NOT NULL,
  sealed TEXT NOT NULL,
  created_at TEXT NOT NULL
);
-- One row per knowledge base opened from a pack.
CREATE TABLE IF NOT EXISTS opened_packs (
  kb_id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  digest TEXT NOT NULL,
  mode TEXT NOT NULL,
  file TEXT NOT NULL,
  status TEXT NOT NULL,
  detail_json TEXT NOT NULL,
  opened_by TEXT,
  opened_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_opened_packs_digest ON opened_packs(workspace_id, digest);
-- A part owner's yes or no to one audience of someone's composition.
CREATE TABLE IF NOT EXISTS pack_approvals (
  kb_id TEXT NOT NULL,
  origin_kb TEXT NOT NULL,
  source_id TEXT NOT NULL,
  audience TEXT NOT NULL,
  status TEXT NOT NULL,
  requested_by TEXT,
  requested_at TEXT NOT NULL,
  decided_by TEXT,
  decided_at TEXT,
  PRIMARY KEY (kb_id, source_id, audience)
);
CREATE INDEX IF NOT EXISTS idx_pack_approvals_origin ON pack_approvals(origin_kb, status);
"""

REQUIRED_COLUMNS = {
    "pack_versions": "created_at",
    "pack_signers": "trusted_at",
    "pack_keys": "created_at",
    "opened_packs": "updated_at",
    "pack_approvals": "decided_at",
}
