"""Durable, non-searchable question companions for indexed documents."""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence.question_companion_budget import reserve_budget as reserve_budget
from pheasant.persistence.question_companion_budget import reserve_budgets as reserve_budgets
from pheasant.persistence.question_companion_schema import REQUIRED_COLUMNS as REQUIRED_COLUMNS
from pheasant.persistence.question_companion_schema import SCHEMA as SCHEMA

logger = logging.getLogger(__name__)


def _claim_valid(rows: Any, claim: tuple[str, int]) -> bool:
    cutoff = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    return bool(
        rows
        and rows[0]["status"] == "running"
        and rows[0]["attempts"] == claim[1]
        and rows[0]["updated_at"] >= cutoff
    )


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
                   q.revision, q.status, q.questions_json, l.lineage_id
              FROM artifacts a LEFT JOIN question_companions q ON q.artifact_id=a.id
              LEFT JOIN question_companion_lineages l ON l.artifact_id=a.id
             WHERE a.id IN ({placeholders})""",
        tuple(artifact_ids),
    )
    result = {}
    for row in rows:
        row = dict(row)
        current_revision = revision(
            row["sha256"] or "", row["path"] or "", row["chunk_digest"] or ""
        )
        if row["revision"] != current_revision or row["lineage_id"] is None:
            result[row["id"]] = {"status": "pending", "revision": current_revision, "questions": []}
        else:
            result[row["id"]] = {
                "status": row["status"],
                "revision": current_revision,
                "questions": json.loads(row["questions_json"]),
            }
    return result


def reconcile(
    state: Any,
    limit: int = 20,
    *,
    artifact_ids: list[str] | None = None,
    more: bool = False,
    enrich: Any = None,
    expected_revision: str | None = None,
    claim: tuple[str, int] | None = None,
) -> int:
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
           LEFT JOIN question_companion_lineages l ON l.artifact_id=a.id
           WHERE (q.artifact_id IS NULL OR l.artifact_id IS NULL
                  OR q.content_hash <> COALESCE(a.sha256, '')
                  OR q.path <> COALESCE(a.relative_path, a.path, '')
                  OR q.policy_version <> ?)
           ORDER BY a.id LIMIT ?""",
        (VERSION, max(1, int(limit))),
    )
    if artifact_ids is not None:
        ids = list(dict.fromkeys(artifact_ids))[: max(1, int(limit))]
        if not ids:
            return 0
    elif backlog:
        ids = [row["id"] for row in backlog]
    else:
        cursor_rows = state.rows("SELECT position FROM question_companion_cursor WHERE id='global'")
        position = cursor_rows[0]["position"] if cursor_rows else ""
        window = state.rows(
            "SELECT id FROM artifacts WHERE id > ? ORDER BY id LIMIT ?",
            (position, max(1, int(limit))),
        )
        if not window:
            state.execute(
                """INSERT INTO question_companion_cursor(id, position) VALUES('global', '')
                   ON CONFLICT (id) DO UPDATE SET position=excluded.position"""
            )
            _prune_orphans(state, limit)
            return 0
        ids = [row["id"] for row in window]
        state.execute(
            """INSERT INTO question_companion_cursor(id, position) VALUES('global', ?)
               ON CONFLICT (id) DO UPDATE SET position=excluded.position""",
            (ids[-1],),
        )
    marks = ",".join("?" for _ in ids)
    candidates = state.rows(
        f"""SELECT a.id, a.sha256, a.source_id, s.knowledge_base_id,
                  COALESCE(a.relative_path, a.path) AS path, d.chunk_digest FROM artifacts a
           JOIN sources s ON s.id=a.source_id
           JOIN LATERAL (SELECT COALESCE(md5(string_agg(c.id || ':' || c.text_hash || ':' ||
                    COALESCE(c.heading_path, ''), '|' ORDER BY c.chunk_index, c.id)), '')
                    AS chunk_digest FROM chunks c
                    JOIN chunks_fts f ON f.chunk_id=c.id WHERE c.artifact_id=a.id) d
             ON TRUE
           LEFT JOIN question_companions q ON q.artifact_id=a.id
           LEFT JOIN question_companion_lineages l ON l.artifact_id=a.id
           WHERE a.id IN ({marks})
             AND (q.artifact_id IS NULL OR l.artifact_id IS NULL
                  OR q.content_hash <> COALESCE(a.sha256, '')
                  OR q.path <> COALESCE(a.relative_path, a.path, '')
                  OR q.chunk_digest <> d.chunk_digest OR q.policy_version <> ? OR ?=1)
           ORDER BY a.id""",
        (*ids, VERSION, int(artifact_ids is not None)),
    )
    for item in candidates:
        item = dict(item)
        artifact_id, content_hash, path = item["id"], item["sha256"] or "", item["path"] or ""
        chunk_digest = item["chunk_digest"]
        rev = revision(content_hash, path, chunk_digest)
        if expected_revision is not None and rev != expected_revision:
            continue
        if claim is not None:
            job_rows = state.rows(
                "SELECT status, attempts, updated_at FROM question_companion_jobs WHERE id=?",
                (claim[0],),
            )
            if not _claim_valid(job_rows, claim):
                continue
        progress_rows = (
            state.rows(
                "SELECT revision, chunk_offset, max_questions FROM question_companion_progress "
                "WHERE artifact_id=?",
                (artifact_id,),
            )
            if more
            else []
        )
        progress = dict(progress_rows[0]) if progress_rows else {}
        offset = progress.get("chunk_offset", 0) if progress.get("revision") == rev else 0
        max_questions = (
            progress.get("max_questions", 128) if progress.get("revision") == rev else 128
        )
        # Allocate the incarnation while holding the same row lock as removal.
        with state.conn:
            locked = state.conn.execute(
                "SELECT id FROM artifacts WHERE id=? FOR UPDATE", (artifact_id,)
            ).fetchall()
            if not locked:
                continue
            snapshot = state.conn.execute(
                """SELECT a.sha256, COALESCE(a.relative_path, a.path) AS path,
                          a.source_id, s.knowledge_base_id,
                          (SELECT COALESCE(md5(string_agg(c.id || ':' || c.text_hash || ':' ||
                            COALESCE(c.heading_path, ''), '|' ORDER BY c.chunk_index, c.id)), '')
                             FROM chunks c JOIN chunks_fts f ON f.chunk_id=c.id
                            WHERE c.artifact_id=a.id) AS chunk_digest
                     FROM artifacts a JOIN sources s ON s.id=a.source_id WHERE a.id=?""",
                (artifact_id,),
            ).fetchall()
            if not snapshot:
                continue
            snap = snapshot[0]
            if (
                (snap["sha256"] or "") != content_hash
                or (snap["path"] or "") != path
                or snap["chunk_digest"] != chunk_digest
                or snap["source_id"] != item["source_id"]
                or snap["knowledge_base_id"] != item["knowledge_base_id"]
            ):
                continue
            chunks = [
                dict(row)
                for row in state.conn.execute(
                    """SELECT c.id AS chunk_id, left(c.text, 65537) AS text,
                          c.heading_path AS section,
                          c.start_line, c.end_line
                     FROM chunks c JOIN chunks_fts f ON f.chunk_id=c.id
                    WHERE c.artifact_id=? ORDER BY c.chunk_index, c.id LIMIT 257 OFFSET ?""",
                    (artifact_id, offset),
                ).fetchall()
            ]
            lineage_rows = state.conn.execute(
                """INSERT INTO question_companion_lineages (artifact_id, lineage_id, created_at)
                   VALUES (?, ?, ?) ON CONFLICT (artifact_id) DO UPDATE
                   SET artifact_id=excluded.artifact_id RETURNING lineage_id""",
                (artifact_id, uuid.uuid4().hex, datetime.now(UTC).isoformat()),
            ).fetchall()
            lineage_id = lineage_rows[0]["lineage_id"]
        try:
            status, questions = generate(
                lineage_id,
                rev,
                path,
                chunks,
                chunk_offset=offset,
                max_questions=max_questions if more else 32,
            )
        except Exception:  # noqa: BLE001 - one malformed document must not stop the pass
            logger.exception("Question companion generation failed for %s", artifact_id)
            status, questions = "failed", []
        page_count = len(questions)
        if enrich is not None and len(chunks) >= 8:
            try:
                if claim is not None:
                    active = state.rows(
                        "SELECT status, attempts, updated_at FROM question_companion_jobs "
                        "WHERE id=?",
                        (claim[0],),
                    )
                    if not _claim_valid(active, claim):
                        continue
                extra = enrich(
                    state,
                    item["knowledge_base_id"],
                    item["source_id"],
                    [
                        {"chunk_id": chunk["chunk_id"], "text": chunk["text"]}
                        for chunk in chunks[:24]
                    ],
                    lineage_id,
                    rev,
                    path=path,
                )
                if extra.get("status") == "ready":
                    known = {question["id"] for question in questions}
                    additions = [q for q in extra.get("questions", []) if q["id"] not in known]
                    questions.extend(additions)
                    if additions and status == "no_supported_questions":
                        status = "ready"
            except Exception:  # noqa: BLE001 - optional provider cannot break reconciliation
                logger.warning("Question companion enrichment failed", exc_info=True)
        with state.conn:
            # The indexer locks this row before replacing the chunks, so the
            # revision check and all derived writes share its commit boundary.
            locked = state.conn.execute(
                "SELECT id FROM artifacts WHERE id=? FOR UPDATE", (artifact_id,)
            ).fetchall()
            if not locked:
                continue
            current = state.conn.execute(
                """SELECT COALESCE(a.sha256, '') AS sha256,
                          COALESCE(a.relative_path, a.path, '') AS path,
                          (SELECT COALESCE(md5(string_agg(c.id || ':' || c.text_hash || ':' ||
                            COALESCE(c.heading_path, ''), '|' ORDER BY c.chunk_index, c.id)), '')
                             FROM chunks c JOIN chunks_fts f ON f.chunk_id=c.id
                            WHERE c.artifact_id=a.id) AS chunk_digest,
                          l.lineage_id, a.source_id, s.knowledge_base_id FROM artifacts a
                     JOIN sources s ON s.id=a.source_id
                     LEFT JOIN question_companion_lineages l ON l.artifact_id=a.id
                    WHERE a.id=?""",
                (artifact_id,),
            ).fetchall()
            if (
                not current
                or current[0]["sha256"] != content_hash
                or current[0]["path"] != path
                or (
                    current[0]["chunk_digest"] != chunk_digest
                    or current[0]["lineage_id"] != lineage_id
                )
            ):
                continue
            if claim is not None:
                active = state.conn.execute(
                    "SELECT status, attempts, updated_at FROM question_companion_jobs "
                    "WHERE id=? FOR UPDATE",
                    (claim[0],),
                ).fetchall()
                if not _claim_valid(active, claim):
                    continue
            previous_rows = state.conn.execute(
                "SELECT revision, status, questions_json FROM question_companions "
                "WHERE artifact_id=?",
                (artifact_id,),
            ).fetchall()
            previous = json.loads(previous_rows[0]["questions_json"]) if previous_rows else []
            if more and previous and previous_rows[0]["revision"] == rev:
                conflict_rows = state.conn.execute(
                    "SELECT question_id FROM question_companion_conflicts "
                    "WHERE artifact_id=? AND revision=?",
                    (artifact_id, rev),
                ).fetchall()
                conflicts = {row["question_id"] for row in conflict_rows}
                merged = {
                    question["id"]: question
                    for question in previous
                    if question["id"] not in conflicts
                }
                for question in questions:
                    question_id = question["id"]
                    if question_id in conflicts:
                        continue
                    prior = merged.get(question_id)
                    if prior and prior.get("answer_revision") != question.get("answer_revision"):
                        merged.pop(question_id, None)
                        conflicts.add(question_id)
                        state.conn.execute(
                            """INSERT INTO question_companion_conflicts
                               (artifact_id, revision, question_id) VALUES (?, ?, ?)
                               ON CONFLICT DO NOTHING""",
                            (artifact_id, rev, question_id),
                        )
                    else:
                        merged[question_id] = question
                questions = list(merged.values())
                if questions and status == "no_supported_questions":
                    status = "ready"
            rows = state.conn.execute(
                """INSERT INTO question_companions
                 (artifact_id, content_hash, path, chunk_digest, policy_version, revision, status,
                  questions_json, updated_at)
               SELECT id, ?, ?, ?, ?, ?, ?, ?, ? FROM artifacts
                WHERE id=? AND COALESCE(sha256, '')=? AND COALESCE(relative_path, path, '')=?
                  AND EXISTS (SELECT 1 FROM question_companion_lineages l
                              WHERE l.artifact_id=artifacts.id AND l.lineage_id=?)
                  AND ? = (SELECT COALESCE(md5(string_agg(c.id || ':' || c.text_hash || ':' ||
                           COALESCE(c.heading_path, ''), '|' ORDER BY c.chunk_index, c.id)), '')
                           FROM chunks c JOIN chunks_fts f ON f.chunk_id=c.id
                          WHERE c.artifact_id=artifacts.id)
               ON CONFLICT (artifact_id) DO UPDATE SET
                 content_hash=excluded.content_hash, path=excluded.path,
                 chunk_digest=excluded.chunk_digest, policy_version=excluded.policy_version,
                 revision=excluded.revision, status=excluded.status,
                 questions_json=excluded.questions_json, updated_at=excluded.updated_at
               WHERE question_companions.revision <> excluded.revision
                  OR question_companions.status <> excluded.status
                  OR question_companions.questions_json <> excluded.questions_json
               RETURNING artifact_id""",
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
                    lineage_id,
                    chunk_digest,
                ),
            ).fetchall()
            unchanged = bool(previous_rows) and (
                previous_rows[0]["revision"] == rev
                and previous_rows[0]["status"] == status
                and previous == questions
            )
            if more and (rows or unchanged):
                if any(len(chunk["text"]) > 65536 for chunk in chunks[:256]):
                    # Do not advance past a unit the bounded generator skipped.
                    next_offset, next_cap = offset, max_questions
                elif status == "budget_deferred" and page_count >= max_questions:
                    next_offset, next_cap = offset, min(4096, max_questions * 2)
                else:
                    next_offset, next_cap = offset + 256, 128
                state.conn.execute(
                    """INSERT INTO question_companion_progress
                       (artifact_id, revision, chunk_offset, max_questions) VALUES (?, ?, ?, ?)
                       ON CONFLICT (artifact_id) DO UPDATE SET revision=excluded.revision,
                       chunk_offset=excluded.chunk_offset, max_questions=excluded.max_questions""",
                    (artifact_id, rev, next_offset, next_cap),
                )
            changed = not previous_rows or (
                previous_rows[0]["revision"] != rev
                or previous_rows[0]["status"] != status
                or previous != questions
            )
            if rows and changed:
                state.conn.execute(
                    "DELETE FROM question_routes WHERE artifact_id=?", (artifact_id,)
                )
                for question in questions:
                    for evidence in question.get("evidence", []):
                        state.conn.execute(
                            """INSERT INTO question_routes
                               (artifact_id, revision, question_id, chunk_id, question)
                               VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
                            (
                                artifact_id,
                                rev,
                                question["id"],
                                evidence["chunk_id"],
                                question["question"],
                            ),
                        )
                now = datetime.now(UTC).isoformat()
                old = {q["id"]: q for q in previous}
                new = {q["id"]: q for q in questions}
                events = []
                for question_id, question in old.items():
                    other = new.get(question_id)
                    if not other or any(
                        question.get(key) != other.get(key)
                        for key in ("answer_revision", "evidence_revision", "label_revision")
                    ):
                        events.append(("superseded", question))
                for question in questions:
                    other = old.get(question["id"])
                    if other == question:
                        continue
                    events.append(("observed", question))
                    kind = "published"
                    if other and other.get("answer_revision") == question.get("answer_revision"):
                        if other.get("evidence_revision") != question.get("evidence_revision"):
                            kind = "evidence_changed"
                    events.append((kind, question))
                for event_type, question in events:
                    state.conn.execute(
                        """INSERT INTO question_companion_history
                           (event_id, artifact_id, lineage_id, question_id, event_type,
                            source_revision, answer_revision, evidence_revision, label_revision,
                            policy_version, observed_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            f"{time.time_ns():020d}-{uuid.uuid4().hex}",
                            hashlib.sha256(artifact_id.encode()).hexdigest(),
                            lineage_id,
                            question["id"],
                            event_type,
                            rev,
                            str(question.get("answer_revision", "")),
                            str(question.get("evidence_revision", "")),
                            str(question.get("label_revision", "")),
                            VERSION,
                            now,
                        ),
                    )
    _prune_orphans(state, limit)
    return len(candidates)


def _prune_orphans(state: Any, limit: int) -> None:
    """Drop payload and lineage only after the committed artifact is gone."""
    orphans = state.rows(
        """SELECT q.artifact_id FROM question_companion_lineages q
           LEFT JOIN artifacts a ON a.id=q.artifact_id WHERE a.id IS NULL
           ORDER BY q.artifact_id LIMIT ?""",
        (max(1, int(limit)),),
    )
    for row in orphans:
        artifact_id = row["artifact_id"]
        with state.conn:
            for table in (
                "question_routes",
                "question_companions",
                "question_companion_progress",
                "question_companion_conflicts",
                "question_companion_lineages",
            ):
                state.conn.execute(
                    f"""DELETE FROM {table} WHERE artifact_id=? AND NOT EXISTS
                        (SELECT 1 FROM artifacts WHERE id=?)""",
                    (artifact_id, artifact_id),
                )


def list_history(state: Any, artifact_id: str) -> list[dict[str, Any]]:
    """Metadata only. The caller must authorize the current document first."""
    return [
        dict(row)
        for row in state.rows(
            """SELECT h.lineage_id, h.question_id, h.event_type, h.source_revision,
                      h.answer_revision, h.evidence_revision, h.label_revision,
                      h.policy_version, h.observed_at
                 FROM question_companion_history h
                 JOIN question_companion_lineages l ON l.lineage_id=h.lineage_id
                WHERE l.artifact_id=? ORDER BY h.observed_at, h.event_id""",
            (artifact_id,),
        )
    ]


def request_job(
    state: Any, artifact_ids: list[str], action: str, actor: str, idempotency_key: str
) -> dict[str, Any]:
    """Enqueue an authorized selection with immutable revisions; callers authorize first."""
    if (
        action not in {"retry", "request_more"}
        or not actor
        or not idempotency_key
        or not artifact_ids
        or len(artifact_ids) > 100
    ):
        raise ValueError("Invalid job request")
    current = list_current(state, artifact_ids)
    if len(current) != len(set(artifact_ids)):
        raise ValueError("One or more selected documents are unavailable")
    targets = [
        {"artifact_id": key, "revision": value["revision"]}
        for key, value in sorted(current.items())
    ]
    now = datetime.now(UTC).isoformat()
    rows = state.execute_returning(
        """INSERT INTO question_companion_jobs
           (id, actor, action, idempotency_key, targets_json, status, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, 'queued', ?, ?) ON CONFLICT (actor, idempotency_key)
           DO UPDATE SET id=question_companion_jobs.id RETURNING *""",
        (uuid.uuid4().hex, actor, action, idempotency_key, json.dumps(targets), now, now),
    )
    row = dict(rows[0])
    if row["action"] != action or json.loads(row["targets_json"]) != targets:
        raise ValueError("Idempotency key already used for a different request")
    return _job(row)


def _job(row: dict[str, Any]) -> dict[str, Any]:
    row = dict(row)
    row["targets"] = json.loads(row.pop("targets_json"))
    row.pop("idempotency_key", None)
    return row


def get_job(state: Any, job_id: str, actor: str) -> dict[str, Any] | None:
    rows = state.rows(
        "SELECT * FROM question_companion_jobs WHERE id=? AND actor=?", (job_id, actor)
    )
    return _job(dict(rows[0])) if rows else None


def process_job(state: Any, *, enrich: Any = None) -> bool:
    """Claim one durable job, verify its immutable document revisions, and recheck."""
    now = datetime.now(UTC)
    stale = (now - timedelta(minutes=5)).isoformat()
    rows = state.execute_returning(
        """UPDATE question_companion_jobs SET status='running', attempts=attempts+1,
                    updated_at=? WHERE id=(
             SELECT id FROM question_companion_jobs
              WHERE status='queued' OR (status='running' AND updated_at<?)
              ORDER BY created_at, id FOR UPDATE SKIP LOCKED LIMIT 1)
            RETURNING *""",
        (now.isoformat(), stale),
    )
    if not rows:
        return False
    job = dict(rows[0])
    targets = json.loads(job["targets_json"])
    current = list_current(state, [target["artifact_id"] for target in targets])
    if any(
        current.get(target["artifact_id"], {}).get("revision") != target["revision"]
        for target in targets
    ):
        status = "stale"
    else:
        try:
            for target in targets:
                live = get_job(state, job["id"], job["actor"])
                if live is None or live["status"] != "running":
                    return True
                reconcile(
                    state,
                    limit=1,
                    artifact_ids=[target["artifact_id"]],
                    more=job["action"] == "request_more",
                    enrich=enrich,
                    expected_revision=target["revision"],
                    claim=(job["id"], job["attempts"]),
                )
            after = list_current(state, [target["artifact_id"] for target in targets])
            if any(
                after.get(target["artifact_id"], {}).get("revision") != target["revision"]
                for target in targets
            ):
                status = "stale"
            else:
                status = (
                    "failed"
                    if any(value["status"] == "failed" for value in after.values())
                    else "succeeded"
                )
        except Exception:  # noqa: BLE001 - retain retryable work
            logger.exception("Question companion job failed")
            status = "queued" if job["attempts"] < 3 else "failed"
    state.execute(
        """UPDATE question_companion_jobs SET status=?, updated_at=?
            WHERE id=? AND status='running' AND attempts=? AND updated_at>=?""",
        (
            status,
            datetime.now(UTC).isoformat(),
            job["id"],
            job["attempts"],
            (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
        ),
    )
    return True


def purge_history(state: Any, before: str, limit: int = 1000) -> int:
    """Remove a bounded batch of metadata older than the retention cutoff."""
    rows = state.execute_returning(
        """DELETE FROM question_companion_history WHERE event_id IN (
             SELECT event_id FROM question_companion_history WHERE observed_at<?
              ORDER BY observed_at, event_id LIMIT ?) RETURNING event_id""",
        (before, max(1, int(limit))),
    )
    return len(rows)


def retract_in_transaction(state: Any, artifact_ids: list[str]) -> None:
    """Forget current payload and lineage inside a confirmed removal transaction."""
    if not artifact_ids:
        return
    marks = ",".join("?" for _ in artifact_ids)
    params = tuple(artifact_ids)
    state.conn.execute(f"SELECT id FROM artifacts WHERE id IN ({marks}) FOR UPDATE", params)
    _record_removed(state, f"a.id IN ({marks})", params)
    for table in (
        "question_routes",
        "question_companions",
        "question_companion_progress",
        "question_companion_conflicts",
        "question_companion_lineages",
    ):
        state.conn.execute(f"DELETE FROM {table} WHERE artifact_id IN ({marks})", params)


def list_jobs(state: Any, actor: str, limit: int = 100) -> list[dict[str, Any]]:
    rows = state.rows(
        """SELECT * FROM question_companion_jobs WHERE actor=?
           ORDER BY created_at DESC, id DESC LIMIT ?""",
        (actor, min(100, max(1, int(limit)))),
    )
    return [_job(dict(row)) for row in rows]


def cancel_job(state: Any, job_id: str, actor: str) -> bool:
    """Cancel future targets; a target already being processed may complete."""
    rows = state.execute_returning(
        """UPDATE question_companion_jobs SET status='cancelled', updated_at=?
           WHERE id=? AND actor=? AND status IN ('queued', 'running') RETURNING id""",
        (datetime.now(UTC).isoformat(), job_id, actor),
    )
    return bool(rows)


def retract_source_in_transaction(state: Any, source_id: str) -> None:
    """Retract a removed source without materializing all its artifact IDs."""
    state.conn.execute("SELECT id FROM artifacts WHERE source_id=? FOR UPDATE", (source_id,))
    _record_removed(state, "a.source_id=?", (source_id,))
    for table in (
        "question_routes",
        "question_companions",
        "question_companion_progress",
        "question_companion_conflicts",
        "question_companion_lineages",
    ):
        state.conn.execute(
            f"DELETE FROM {table} WHERE artifact_id IN "
            "(SELECT id FROM artifacts WHERE source_id=?)",
            (source_id,),
        )


def _record_removed(state: Any, predicate: str, params: tuple) -> None:
    """Keep metadata of support removal without retaining quoted content."""
    rows = state.conn.execute(
        """SELECT a.id, q.revision, q.questions_json, q.policy_version, l.lineage_id
             FROM artifacts a JOIN question_companions q ON q.artifact_id=a.id
             JOIN question_companion_lineages l ON l.artifact_id=a.id WHERE """
        + predicate,
        params,
    ).fetchall()
    now = datetime.now(UTC).isoformat()
    for row in rows:
        for question in json.loads(row["questions_json"]):
            state.conn.execute(
                """INSERT INTO question_companion_history
                   (event_id, artifact_id, lineage_id, question_id, event_type,
                    source_revision, answer_revision, evidence_revision, label_revision,
                    policy_version, observed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    f"{time.time_ns():020d}-{uuid.uuid4().hex}",
                    hashlib.sha256(row["id"].encode()).hexdigest(),
                    row["lineage_id"],
                    question["id"],
                    "support_removed",
                    row["revision"],
                    str(question.get("answer_revision", "")),
                    str(question.get("evidence_revision", "")),
                    str(question.get("label_revision", "")),
                    row["policy_version"],
                    now,
                ),
            )
