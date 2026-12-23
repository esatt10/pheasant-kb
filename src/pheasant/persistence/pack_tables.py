from __future__ import annotations

import json
import threading
import time
from typing import Any

from pheasant.persistence import cache_key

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
-- A knowledge base this region publishes, and the version it is at.
CREATE TABLE IF NOT EXISTS pack_series (
  series TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  digest TEXT NOT NULL,
  sections_json TEXT NOT NULL,
  settings_json TEXT NOT NULL,
  created_by TEXT,
  updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_pack_series_kb ON pack_series(kb_id);
-- Every published version, with the file that takes the one before it here.
CREATE TABLE IF NOT EXISTS pack_releases (
  series TEXT NOT NULL,
  version INTEGER NOT NULL,
  digest TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  base_digest TEXT,
  delta_digest TEXT,
  delta_bytes INTEGER,
  created_at TEXT NOT NULL,
  PRIMARY KEY (series, version)
);
-- Documents withdrawn from every version up to and including `through`.
CREATE TABLE IF NOT EXISTS pack_redactions (
  series TEXT NOT NULL,
  document TEXT NOT NULL,
  through INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (series, document)
);
-- The versions a mounted or subscribed knowledge base can go back to.
CREATE TABLE IF NOT EXISTS pack_held (
  kb_id TEXT NOT NULL,
  digest TEXT NOT NULL,
  version INTEGER NOT NULL,
  held_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, digest)
);
-- What someone keeps beside a pack whose passage changed under it.
CREATE TABLE IF NOT EXISTS pack_flags (
  kb_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  item TEXT NOT NULL,
  reason TEXT NOT NULL,
  path TEXT NOT NULL,
  version INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, kind, item)
);
-- A signing key replaced by another, in the old key's own words.
CREATE TABLE IF NOT EXISTS pack_handovers (
  from_fingerprint TEXT PRIMARY KEY,
  statement TEXT,
  withdrawn INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
"""

REQUIRED_COLUMNS = {
    "pack_versions": "created_at",
    "pack_signers": "trusted_at",
    "pack_keys": "created_at",
    "opened_packs": "updated_at",
    "pack_approvals": "decided_at",
    "pack_series": "updated_at",
    "pack_releases": "delta_bytes",
    "pack_redactions": "through",
    "pack_held": "held_at",
    "pack_flags": "version",
    "pack_handovers": "withdrawn",
}

PARTIAL_SECONDS = 5.0
_PARTIAL: dict[int, tuple[float, dict[str, dict[str, Any]]]] = {}
_LOCK = threading.Lock()


def partial(state: Any) -> dict[str, dict[str, Any]]:
    key = cache_key.of(state)
    with _LOCK:
        held = _PARTIAL.get(key)
    if held is not None and held[0] > time.monotonic():
        return held[1]
    try:
        rows = state.rows(
            "SELECT kb_id, status, detail_json FROM opened_packs "
            "WHERE status IN ('catching_up', 'text_only')"
        )
    except Exception:  # noqa: BLE001 - a store without the table has opened nothing
        rows = []
    found = {}
    for row in rows:
        detail = json.loads(row["detail_json"] or "{}")
        found[str(row["kb_id"])] = {
            "status": str(row["status"]),
            "waiting": int(detail.get("passages_waiting") or 0),
            "sources": [str(name) for name in detail.get("sources") or []],
        }
    with _LOCK:
        if len(_PARTIAL) > 64:
            _PARTIAL.clear()
        _PARTIAL[key] = (time.monotonic() + PARTIAL_SECONDS, found)
    return found


_FOLLOWED: dict[int, tuple[float, dict[str, dict[str, Any]]]] = {}


def followed(state: Any) -> dict[str, dict[str, Any]]:
    key = cache_key.of(state)
    with _LOCK:
        held = _FOLLOWED.get(key)
    if held is not None and held[0] > time.monotonic():
        return held[1]
    try:
        rows = state.rows(
            "SELECT kb_id, workspace_id, digest, file, mode, detail_json, updated_at "
            "FROM opened_packs "
            "WHERE mode IN ('mount', 'subscribe')"
        )
    except Exception:  # noqa: BLE001 - a store without the table has opened nothing
        rows = []
    found = {
        str(row["kb_id"]): {**dict(row), "detail": json.loads(row["detail_json"] or "{}")}
        for row in rows
    }
    with _LOCK:
        if len(_FOLLOWED) > 64:
            _FOLLOWED.clear()
        _FOLLOWED[key] = (time.monotonic() + PARTIAL_SECONDS, found)
    return found


def own_index_sources(state: Any) -> frozenset[str]:
    return frozenset(
        str(name)
        for row in followed(state).values()
        if row["detail"].get("index") == "pack"
        for name in row["detail"].get("sources") or []
    )


def partial_sources(state: Any) -> frozenset[str]:
    return frozenset(name for row in partial(state).values() for name in row["sources"])


def forget_partial() -> None:
    with _LOCK:
        _PARTIAL.clear()
        _FOLLOWED.clear()
