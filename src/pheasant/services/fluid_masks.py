"""Compiled cut masks lifting the 50-origin / 100-candidate pilot ceilings."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

PILOT_ORIGINS = 50
MAX_COMPILED_ORIGINS = 500
MAX_COMPILED_FETCH = 5000

SCHEMA = """
CREATE TABLE IF NOT EXISTS fluid_cut_masks (
  cut_hash TEXT NOT NULL,
  revision_fingerprint TEXT NOT NULL,
  artifact_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  relative_path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  compiled_at TEXT NOT NULL,
  PRIMARY KEY(cut_hash, artifact_id)
);
CREATE INDEX IF NOT EXISTS idx_fluid_cut_masks_source
  ON fluid_cut_masks(cut_hash, source_id, relative_path);
"""


def initialize(state: Any) -> None:
    with state.backend.conn as conn:
        conn.executescript(SCHEMA)


def mask_hash(documents: list[dict[str, Any]]) -> str:
    payload = sorted(
        (
            str(d.get("id") or ""),
            str(d.get("source") or ""),
            str(d.get("path") or ""),
            str(d.get("sha256") or ""),
        )
        for d in documents
    )
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode("utf-8")).hexdigest()


def compile_mask(state: Any, documents: list[dict[str, Any]], revision_fp: str) -> str:
    """Persist a compiled cut mask for SQL JOIN pushdown on large compositions."""
    initialize(state)
    chash = mask_hash(documents)
    now = datetime.now(UTC).isoformat()
    with state.backend.conn as conn:
        existing = conn.execute(
            "SELECT 1 FROM fluid_cut_masks WHERE cut_hash=? AND revision_fingerprint=? LIMIT 1",
            (chash, revision_fp),
        ).fetchone()
        if existing:
            return chash
        conn.execute("DELETE FROM fluid_cut_masks WHERE cut_hash=?", (chash,))
        for doc in documents:
            paths = doc.get("permitted_paths") or [doc]
            for p in paths:
                conn.execute(
                    "INSERT INTO fluid_cut_masks("
                    "cut_hash, revision_fingerprint, artifact_id, source_id, "
                    "relative_path, sha256, compiled_at"
                    ") VALUES(?,?,?,?,?,?,?) ON CONFLICT(cut_hash, artifact_id) DO NOTHING",
                    (
                        chash,
                        revision_fp,
                        str(doc["id"]),
                        str(p.get("source") or doc["source"]),
                        str(p.get("path") or doc["path"]),
                        str(p.get("sha256") or doc.get("sha256") or ""),
                        now,
                    ),
                )
    return chash


def search_with_mask(state: Any, chash: str, query: str, limit: int = 100) -> list[dict[str, Any]]:
    """SQL pushdown search over a compiled cut mask (no 100-candidate cap)."""
    initialize(state)
    words = [
        w for w in "".join(c if c.isalnum() else " " for c in query.lower()).split() if len(w) > 2
    ][:16]
    if not words:
        return []
    rows = state.rows(
        "WITH q AS (SELECT to_tsquery('simple', ?) AS query) "
        "SELECT f.chunk_id, f.artifact_id, f.source_id, m.relative_path, m.sha256, "
        "f.text, f.heading_path, ts_rank_cd(f.search_vector, q.query) AS score "
        "FROM fluid_cut_masks m "
        "JOIN chunks_fts f ON f.artifact_id=m.artifact_id AND f.source_id=m.source_id "
        "CROSS JOIN q "
        "WHERE m.cut_hash=? AND f.search_vector @@ q.query "
        "ORDER BY score DESC, f.chunk_id LIMIT ?",
        (" | ".join(words), chash, max(1, min(int(limit), MAX_COMPILED_FETCH))),
    )
    return [dict(r) for r in rows]
