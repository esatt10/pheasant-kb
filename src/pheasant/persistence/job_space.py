from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

SCHEMA = """
-- A space several agents share for one job (`persistence/job_space.py`).
CREATE TABLE IF NOT EXISTS agent_jobs (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  principal TEXT NOT NULL,
  key TEXT NOT NULL,
  task TEXT NOT NULL,
  agent TEXT,
  created_at TEXT NOT NULL,
  touched_at TEXT NOT NULL,
  closed_at TEXT,
  closed_reason TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_jobs_key
  ON agent_jobs(kb_id, principal, key) WHERE closed_at IS NULL;
-- One part of it. Only the holder of the newest epoch may finish it.
CREATE TABLE IF NOT EXISTS agent_job_parts (
  job_id TEXT NOT NULL REFERENCES agent_jobs(id) ON DELETE CASCADE,
  part INTEGER NOT NULL,
  title TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'open',
  agent TEXT,
  epoch INTEGER NOT NULL DEFAULT 0,
  claimed_until TEXT,
  result TEXT,
  finished_at TEXT,
  PRIMARY KEY (job_id, part)
);
"""
REQUIRED_COLUMNS = {"agent_jobs": "closed_reason", "agent_job_parts": "claimed_until"}


def now() -> str:
    return datetime.now(UTC).isoformat()


def _until(minutes: float) -> str:
    return (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat()


def open_job(
    store: Any, *, kb_id: str, principal: str, key: str, task: str, agent: str, parts: list[str]
) -> tuple[str, bool]:
    job_id, stamp = f"aj-{uuid.uuid4().hex[:20]}", now()
    with store.conn:
        made = store.rows(
            "INSERT INTO agent_jobs(id, kb_id, principal, key, task, agent, created_at, "
            "touched_at) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(kb_id, principal, key) "
            "WHERE closed_at IS NULL DO UPDATE SET touched_at=excluded.touched_at RETURNING id",
            (job_id, kb_id, principal, key, task, agent or None, stamp, stamp),
        )
        held = str(made[0]["id"])
        if held == job_id:
            add_parts(store, job_id, parts)
    return held, held == job_id


def add_parts(store: Any, job_id: str, parts: list[str]) -> None:
    store.conn.execute("SELECT id FROM agent_jobs WHERE id=? FOR UPDATE", (job_id,))
    store.conn.execute(
        "INSERT INTO agent_job_parts(job_id, part, title) SELECT ?, "
        "(SELECT COALESCE(MAX(part), 0) FROM agent_job_parts WHERE job_id=?) "
        "+ ROW_NUMBER() OVER (ORDER BY n), title FROM unnest(?::text[]) "
        "WITH ORDINALITY AS w(title, n) WHERE NOT EXISTS (SELECT 1 FROM agent_job_parts p "
        "WHERE p.job_id=? AND p.title=w.title)",
        (job_id, job_id, list(dict.fromkeys(parts)), job_id),
    )


def job(store: Any, job_id: str) -> dict[str, Any] | None:
    rows = store.rows("SELECT * FROM agent_jobs WHERE id=?", (job_id,))
    return dict(rows[0]) if rows else None


def parts(store: Any, job_id: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in store.rows(
            "SELECT part, title, state, agent, epoch, claimed_until, result, finished_at "
            "FROM agent_job_parts WHERE job_id=? ORDER BY part",
            (job_id,),
        )
    ]


def claim(
    store: Any, job_id: str, agent: str, minutes: float, part: int | None = None
) -> dict[str, Any] | None:
    stamp = now()
    with store.conn:
        rows = store.rows(
            "UPDATE agent_job_parts SET state='claimed', agent=?, epoch=epoch+1, claimed_until=? "
            "WHERE job_id=? AND part=(SELECT p.part FROM agent_job_parts p "
            "JOIN agent_jobs j ON j.id=p.job_id AND j.closed_at IS NULL WHERE p.job_id=? "
            "AND (p.state='open' OR (p.state='claimed' AND p.claimed_until < ?)) "
            "AND (?::int IS NULL OR p.part=?::int) ORDER BY p.part LIMIT 1 "
            "FOR UPDATE OF p SKIP LOCKED) RETURNING part, title, epoch, claimed_until",
            (agent, _until(minutes), job_id, job_id, stamp, part, part),
        )
        store.conn.execute("UPDATE agent_jobs SET touched_at=? WHERE id=?", (stamp, job_id))
    return dict(rows[0]) if rows else None


def extend(store: Any, job_id: str, part: int, epoch: int, minutes: float) -> dict | None:
    rows = store.execute_returning(
        "UPDATE agent_job_parts SET claimed_until=? WHERE job_id=? AND part=? AND epoch=? "
        "AND state='claimed' RETURNING part, title, epoch, claimed_until",
        (_until(minutes), job_id, part, epoch),
    )
    return dict(rows[0]) if rows else None


def finish(store: Any, job_id: str, part: int, epoch: int, result: str) -> bool:
    rows = store.execute_returning(
        "UPDATE agent_job_parts SET state='done', result=?, finished_at=? WHERE job_id=? "
        "AND part=? AND epoch=? AND state='claimed' AND EXISTS (SELECT 1 FROM agent_jobs j "
        "WHERE j.id=? AND j.closed_at IS NULL) RETURNING part",
        (result or None, now(), job_id, part, epoch, job_id),
    )
    return bool(rows)


def close(store: Any, job_id: str, reason: str) -> bool:
    return bool(
        store.execute_returning(
            "UPDATE agent_jobs SET closed_at=?, closed_reason=? WHERE id=? AND closed_at IS NULL "
            "RETURNING id",
            (now(), reason, job_id),
        )
    )


def close_idle(store: Any, hours: float) -> int:
    before = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
    return len(
        store.execute_returning(
            "UPDATE agent_jobs SET closed_at=?, closed_reason='idle' WHERE closed_at IS NULL "
            "AND touched_at < ? RETURNING id",
            (now(), before),
        )
    )


def default_key(task: str, session: str) -> str:
    return json.dumps([" ".join(task.split()).casefold()[:400], session])
