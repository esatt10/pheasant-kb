"""Durable, non-searchable question companions for indexed documents."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS question_companions (
  artifact_id TEXT PRIMARY KEY,
  content_hash TEXT NOT NULL,
  path TEXT NOT NULL,
  chunk_digest TEXT NOT NULL,
  policy_version TEXT NOT NULL,
  revision TEXT NOT NULL,
  status TEXT NOT NULL,
  questions_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
"""
REQUIRED_COLUMNS = {"question_companions": "policy_version"}


def revision(content_hash: str, path: str, chunk_digest: str) -> str:
    from pheasant.companion_rules import VERSION

    data = json.dumps([content_hash, path, chunk_digest, VERSION], ensure_ascii=False).encode()
    return hashlib.sha256(data).hexdigest()


def list_current(state: Any, artifact_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Return only current companions, treating missing and stale rows as pending.

    The caller owns document visibility and must authorize IDs before calling.
    """
    if not artifact_ids:
        return {}
    placeholders = ",".join("?" for _ in artifact_ids)
    rows = state.rows(
        f"""SELECT a.id, a.sha256, COALESCE(a.relative_path, a.path) AS path,
                   (SELECT COALESCE(md5(string_agg(c.id || ':' || c.text_hash || ':' ||
                           COALESCE(c.heading_path, ''), '|' ORDER BY c.chunk_index, c.id)), '')
                      FROM chunks c JOIN chunks_fts f ON f.chunk_id=c.id
                     WHERE c.artifact_id=a.id) AS chunk_digest,
                   q.revision, q.status, q.questions_json
              FROM artifacts a LEFT JOIN question_companions q ON q.artifact_id=a.id
             WHERE a.id IN ({placeholders})""",
        tuple(artifact_ids),
    )
    result = {}
    for row in rows:
        row = dict(row)
        current_revision = revision(
            row["sha256"] or "", row["path"] or "", row["chunk_digest"] or ""
        )
        if row["revision"] != current_revision:
            result[row["id"]] = {"status": "pending", "revision": current_revision, "questions": []}
        else:
            result[row["id"]] = {
                "status": row["status"],
                "revision": current_revision,
                "questions": json.loads(row["questions_json"]),
            }
    return result


def reconcile(state: Any, limit: int = 20) -> int:
    """Reconcile a bounded batch from committed, searchable chunk rows.

    The conditional upsert prevents a slow worker from overwriting a newer
    artifact revision. Concurrent workers doing the same work are harmless.
    """
    from pheasant.companion_rules import VERSION, generate

    # Find new/changed documents without hashing the entire corpus. Once that
    # backlog is drained, walk a bounded window to detect rechunking of bytes
    # whose artifact hash did not change.
    backlog = state.rows(
        """SELECT a.id FROM artifacts a
           LEFT JOIN question_companions q ON q.artifact_id=a.id
           WHERE (q.artifact_id IS NULL OR q.content_hash <> COALESCE(a.sha256, '')
                  OR q.path <> COALESCE(a.relative_path, a.path, '')
                  OR q.policy_version <> ?)
           ORDER BY a.id LIMIT ?""",
        (VERSION, max(1, int(limit))),
    )
    if backlog:
        ids = [row["id"] for row in backlog]
    else:
        window = state.rows(
            "SELECT id FROM artifacts WHERE id > ? ORDER BY id LIMIT ?",
            (getattr(state, "_companion_sweep_cursor", ""), max(1, int(limit))),
        )
        if not window:
            state._companion_sweep_cursor = ""
            state.execute(
                """DELETE FROM question_companions WHERE artifact_id IN (
                     SELECT q.artifact_id FROM question_companions q
                     LEFT JOIN artifacts a ON a.id=q.artifact_id
                     WHERE a.id IS NULL ORDER BY q.artifact_id LIMIT ?)""",
                (max(1, int(limit)),),
            )
            return 0
        ids = [row["id"] for row in window]
        state._companion_sweep_cursor = ids[-1]
    marks = ",".join("?" for _ in ids)
    candidates = state.rows(
        f"""SELECT a.id, a.sha256, COALESCE(a.relative_path, a.path) AS path,
                  d.chunk_digest FROM artifacts a
           JOIN LATERAL (SELECT COALESCE(md5(string_agg(c.id || ':' || c.text_hash || ':' ||
                    COALESCE(c.heading_path, ''), '|' ORDER BY c.chunk_index, c.id)), '')
                    AS chunk_digest FROM chunks c
                    JOIN chunks_fts f ON f.chunk_id=c.id WHERE c.artifact_id=a.id) d
             ON TRUE
           LEFT JOIN question_companions q ON q.artifact_id=a.id
           WHERE a.id IN ({marks})
             AND (q.artifact_id IS NULL OR q.content_hash <> COALESCE(a.sha256, '')
                  OR q.path <> COALESCE(a.relative_path, a.path, '')
                  OR q.chunk_digest <> d.chunk_digest OR q.policy_version <> ?)
           ORDER BY a.id""",
        (*ids, VERSION),
    )
    for item in candidates:
        item = dict(item)
        artifact_id, content_hash, path = item["id"], item["sha256"] or "", item["path"] or ""
        chunk_digest = item["chunk_digest"]
        rev = revision(content_hash, path, chunk_digest)
        chunks = [
            dict(row)
            for row in state.rows(
                """SELECT c.id AS chunk_id, c.text, c.heading_path AS section
                 FROM chunks c JOIN chunks_fts f ON f.chunk_id=c.id
                WHERE c.artifact_id=? ORDER BY c.chunk_index, c.id LIMIT 257""",
                (artifact_id,),
            )
        ]
        try:
            status, questions = generate(artifact_id, rev, path, chunks)
        except Exception:  # noqa: BLE001 - one malformed document must not stop the pass
            logger.exception("Question companion generation failed for %s", artifact_id)
            status, questions = "failed", []
        state.execute(
            """INSERT INTO question_companions
                 (artifact_id, content_hash, path, chunk_digest, policy_version, revision, status,
                  questions_json, updated_at)
               SELECT id, ?, ?, ?, ?, ?, ?, ?, ? FROM artifacts
                WHERE id=? AND COALESCE(sha256, '')=? AND COALESCE(relative_path, path, '')=?
                  AND ? = (SELECT COALESCE(md5(string_agg(c.id || ':' || c.text_hash || ':' ||
                           COALESCE(c.heading_path, ''), '|' ORDER BY c.chunk_index, c.id)), '')
                           FROM chunks c JOIN chunks_fts f ON f.chunk_id=c.id
                          WHERE c.artifact_id=artifacts.id)
               ON CONFLICT (artifact_id) DO UPDATE SET
                 content_hash=excluded.content_hash, path=excluded.path,
                 chunk_digest=excluded.chunk_digest, policy_version=excluded.policy_version,
                 revision=excluded.revision, status=excluded.status,
                 questions_json=excluded.questions_json, updated_at=excluded.updated_at""",
            (
                content_hash,
                path,
                chunk_digest,
                VERSION,
                rev,
                status,
                json.dumps(questions, ensure_ascii=False),
                datetime.now(UTC).isoformat(),
                artifact_id,
                content_hash,
                path,
                chunk_digest,
            ),
        )
    state.execute(
        """DELETE FROM question_companions WHERE artifact_id IN (
             SELECT q.artifact_id FROM question_companions q
              LEFT JOIN artifacts a ON a.id=q.artifact_id
              WHERE a.id IS NULL ORDER BY q.artifact_id LIMIT ?)""",
        (max(1, int(limit)),),
    )
    return len(candidates)
