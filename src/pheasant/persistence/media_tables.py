from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

SCHEMA = """
-- One row for each page file, picture or recording that is read, with where the
-- reading stands and what it cost (`media/reader.py`).
CREATE TABLE IF NOT EXISTS media_jobs (
  artifact_id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  relative_path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  content_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  mode TEXT NOT NULL,
  origin TEXT NOT NULL DEFAULT 'own',
  file_path TEXT,
  sidecar TEXT,
  state TEXT NOT NULL,
  reason TEXT,
  code TEXT,
  units_done INTEGER NOT NULL DEFAULT 0,
  units_total INTEGER NOT NULL DEFAULT 0,
  duration_ms BIGINT,
  pages INTEGER,
  estimate_micros BIGINT,
  spent_micros BIGINT NOT NULL DEFAULT 0,
  attempts INTEGER NOT NULL DEFAULT 0,
  next_try_at TEXT,
  down_since TEXT,
  approved_by TEXT,
  owner TEXT,
  heartbeat_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_media_jobs_state ON media_jobs(state, next_try_at);
CREATE INDEX IF NOT EXISTS idx_media_jobs_source ON media_jobs(source_id, state);
-- What each finished step found, so a stopped job never pays for it twice.
CREATE TABLE IF NOT EXISTS media_parts (
  content_id TEXT NOT NULL,
  step TEXT NOT NULL,
  n BIGINT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (content_id, step, n)
);
-- Where an indexed passage sits: its page, picture or seconds.
CREATE TABLE IF NOT EXISTS chunk_places (
  chunk_id TEXT PRIMARY KEY,
  artifact_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  content_id TEXT NOT NULL,
  place_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunk_places_artifact ON chunk_places(artifact_id);
CREATE INDEX IF NOT EXISTS idx_chunk_places_source ON chunk_places(source_id);
-- A person's word on a sponsor segment, kept across syncs.
CREATE TABLE IF NOT EXISTS media_marks (
  content_id TEXT NOT NULL,
  start_ms BIGINT NOT NULL,
  end_ms BIGINT NOT NULL,
  verdict TEXT NOT NULL,
  marked_by TEXT,
  marked_at TEXT NOT NULL,
  PRIMARY KEY (content_id, start_ms, end_ms)
);
-- What a source's owner chose for its recordings.
CREATE TABLE IF NOT EXISTS media_sources (
  source_id TEXT PRIMARY KEY,
  needs_speakers INTEGER NOT NULL DEFAULT 0,
  sponsors TEXT NOT NULL DEFAULT 'auto',
  updated_by TEXT,
  updated_at TEXT NOT NULL
);
"""

REQUIRED_COLUMNS = {
    "media_jobs": "updated_at",
    "media_parts": "created_at",
    "chunk_places": "place_json",
    "media_marks": "marked_at",
    "media_sources": "updated_at",
}

MEASURING = "measuring"
MEASURED = "measured"
WAITING = "waiting"
ASKING = "needs_approval"
READING = "reading"
READY = "ready"
APPLIED = "applied"
UNREADABLE = "unreadable"
GONE = "gone"
OPEN = (MEASURING, MEASURED, WAITING, ASKING, READING, READY)
MOST_ATTEMPTS = 5


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def after(seconds: float) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def seconds_since(stamp: str | None) -> float:
    if not stamp:
        return 0.0
    return max(0.0, (datetime.now(UTC) - datetime.fromisoformat(stamp)).total_seconds())


def content_id(kb_id: str, sha256: str, extra: str = "") -> str:
    return hashlib.sha256("\x1f".join((kb_id, sha256, extra)).encode()).hexdigest()[:40]


def job(state: Any, artifact_id: str) -> dict[str, Any] | None:
    rows = state.rows("SELECT * FROM media_jobs WHERE artifact_id=?", (artifact_id,))
    return dict(rows[0]) if rows else None


def want(state: Any, row: dict[str, Any]) -> None:
    stamp = now()
    values = {
        "origin": "own",
        "file_path": None,
        "sidecar": None,
        "state": MEASURING,
        **row,
        "created_at": stamp,
        "updated_at": stamp,
    }
    names = list(values)
    kept = {"artifact_id", "created_at"}
    state.execute(
        f"INSERT INTO media_jobs({', '.join(names)}) VALUES({', '.join('?' for _ in names)}) "
        "ON CONFLICT(artifact_id) DO UPDATE SET "
        + ", ".join(f"{name}=excluded.{name}" for name in names if name not in kept)
        + ", reason=NULL, code=NULL, attempts=0, next_try_at=NULL, down_since=NULL, owner=NULL, "
        "units_done=0, units_total=0, spent_micros=0, approved_by=NULL",
        tuple(values.values()),
    )


def change(store: Any, artifact: str, held_by: str | None = None, /, **values: Any) -> bool:
    values["updated_at"] = now()
    held = " AND owner=?" if held_by else ""
    return bool(
        store.execute_returning(
            f"UPDATE media_jobs SET {', '.join(f'{name}=?' for name in values)} "
            f"WHERE artifact_id=?{held} RETURNING artifact_id",
            (*values.values(), artifact, *([held_by] if held_by else [])),
        )
    )


def claim(state: Any, owner: str, start: str, during: str, stale_seconds: float) -> dict | None:
    stamp, stale = now(), after(-stale_seconds)
    rows = state.execute_returning(
        "UPDATE media_jobs SET owner=?, heartbeat_at=?, updated_at=?, state=? WHERE artifact_id=("
        "SELECT artifact_id FROM media_jobs WHERE (state=? AND owner IS NULL "
        "AND (next_try_at IS NULL OR next_try_at <= ?) AND NOT EXISTS ("
        "SELECT 1 FROM media_jobs same WHERE same.content_id=media_jobs.content_id "
        "AND same.state=? AND same.owner IS NOT NULL AND same.heartbeat_at >= ?)) "
        "OR (state=? AND owner IS NOT NULL AND heartbeat_at < ?) "
        "ORDER BY CASE WHEN kind IN ('video', 'audio') THEN 1 ELSE 0 END, created_at "
        "LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *",
        (owner, stamp, stamp, during, start, stamp, during, stale, during, stale),
    )
    return dict(rows[0]) if rows else None


def settle(state: Any, kb_id: str, limit_micros: int) -> str | None:
    held = {
        str(row["state"]): (int(row["files"]), int(row["micros"]))
        for row in state.rows(
            "SELECT state, COUNT(*) AS files, "
            "CAST(COALESCE(SUM(estimate_micros), 0) AS BIGINT) AS micros FROM media_jobs "
            "WHERE kb_id=? AND approved_by IS NULL AND state = ANY(?::text[]) GROUP BY state",
            (kb_id, [MEASURING, MEASURED, WAITING, ASKING]),
        )
    }
    if held.get(MEASURING) or not held.get(MEASURED):
        return None
    state.execute(
        "UPDATE media_jobs SET state=?, updated_at=? WHERE kb_id=? AND state=? "
        "AND COALESCE(estimate_micros, 0)=0",
        (WAITING, now(), kb_id, MEASURED),
    )
    total = sum(micros for _, micros in held.values())
    moved = ASKING if total > limit_micros else WAITING
    state.execute(
        "UPDATE media_jobs SET state=?, updated_at=? WHERE kb_id=? AND state=?",
        (moved, now(), kb_id, MEASURED),
    )
    return moved


def beat(state: Any, artifact_id: str, owner: str) -> bool:
    return change(state, artifact_id, owner, heartbeat_at=now())


def keep(state: Any, content: str, step: str, n: int, payload: Any) -> None:
    state.execute(
        "INSERT INTO media_parts(content_id, step, n, payload_json, created_at) "
        "VALUES(?,?,?,?,?) ON CONFLICT(content_id, step, n) DO UPDATE SET "
        "payload_json=excluded.payload_json, created_at=excluded.created_at",
        (
            content,
            step,
            int(n),
            json.dumps(payload, ensure_ascii=False).replace("\\u0000", ""),
            now(),
        ),
    )


def part(state: Any, content: str, step: str, n: int = 0) -> Any:
    rows = state.rows(
        "SELECT payload_json FROM media_parts WHERE content_id=? AND step=? AND n=?",
        (content, step, int(n)),
    )
    return json.loads(rows[0]["payload_json"]) if rows else None


def parts(state: Any, content: str, step: str) -> dict[int, Any]:
    rows = state.rows(
        "SELECT n, payload_json FROM media_parts WHERE content_id=? AND step=? ORDER BY n",
        (content, step),
    )
    return {int(row["n"]): json.loads(row["payload_json"]) for row in rows}


def drop_parts(state: Any, content: str, steps: Iterable[str]) -> None:
    state.execute(
        "DELETE FROM media_parts WHERE content_id=? AND step = ANY(?::text[])",
        (content, list(steps)),
    )


def place(state: Any, artifact_id: str, rows: Sequence[tuple[str, str, str, dict]]) -> None:
    held = {
        str(row["chunk_id"])
        for row in state.rows(
            "SELECT chunk_id FROM chunk_places WHERE artifact_id=?", (artifact_id,)
        )
    }
    if rows:
        state.backend.executemany(
            "INSERT INTO chunk_places(chunk_id, artifact_id, source_id, content_id, place_json) "
            "VALUES(?,?,?,?,?) ON CONFLICT(chunk_id) DO UPDATE SET "
            "content_id=excluded.content_id, place_json=excluded.place_json",
            [
                (chunk, artifact_id, source, content, json.dumps(payload, ensure_ascii=False))
                for chunk, source, content, payload in rows
            ],
        )
    gone = sorted(held - {row[0] for row in rows})
    if gone:
        state.execute("DELETE FROM chunk_places WHERE chunk_id = ANY(?::text[])", (gone,))


def places(state: Any, chunk_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    return _places(state, "chunk_id", chunk_ids)


def places_in(state: Any, artifact_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    return _places(state, "artifact_id", artifact_ids)


def _places(state: Any, column: str, ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    if not ids:
        return {}
    rows = state.rows(
        "SELECT chunk_id, artifact_id, source_id, content_id, place_json FROM chunk_places "
        f"WHERE {column} = ANY(?::text[])",
        (list(ids),),
    )
    return {
        str(row["chunk_id"]): {
            **json.loads(row["place_json"]),
            "content_id": str(row["content_id"]),
            "artifact_id": str(row["artifact_id"]),
            "source_id": str(row["source_id"]),
        }
        for row in rows
    }


def of_artifact(state: Any, artifact_id: str) -> list[dict[str, Any]]:
    rows = state.rows(
        "SELECT p.chunk_id, p.content_id, p.place_json, c.chunk_index, c.text FROM chunk_places p "
        "JOIN chunks c ON c.id = p.chunk_id WHERE p.artifact_id=? ORDER BY c.chunk_index",
        (artifact_id,),
    )
    return [
        {
            **json.loads(row["place_json"]),
            "chunk_id": str(row["chunk_id"]),
            "content_id": str(row["content_id"]),
            "text": str(row["text"]),
        }
        for row in rows
    ]


def marks(state: Any, content: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            "SELECT start_ms, end_ms, verdict, marked_by, marked_at FROM media_marks "
            "WHERE content_id=? ORDER BY start_ms",
            (content,),
        )
    ]


def mark(state: Any, content: str, start_ms: int, end_ms: int, verdict: str, actor: str) -> None:
    state.execute(
        "INSERT INTO media_marks(content_id, start_ms, end_ms, verdict, marked_by, marked_at) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(content_id, start_ms, end_ms) DO UPDATE SET "
        "verdict=excluded.verdict, marked_by=excluded.marked_by, marked_at=excluded.marked_at",
        (content, int(start_ms), int(end_ms), verdict, actor, now()),
    )


def with_mark(unit: dict[str, Any], said: Sequence[dict[str, Any]]) -> dict[str, Any]:
    for one in said:
        found = unit.get("sponsor")
        middle = (unit["start_ms"] + unit["end_ms"]) / 2
        if not one["start_ms"] <= middle < one["end_ms"]:
            continue
        if one["verdict"] == "not_an_ad" and found:
            unit = {**unit, "sponsor": {**found, "mark": "cleared", "by": "person"}}
        elif one["verdict"] == "ad":
            unit = {**unit, "sponsor": {**(found or {}), "mark": "sure", "by": "person"}}
    return unit


def mark_places(state: Any, rows: Sequence[tuple[str, dict[str, Any]]]) -> None:
    for chunk, sponsor in rows:
        state.execute(
            "UPDATE chunk_places SET place_json=CAST(jsonb_set(CAST(place_json AS jsonb), "
            "'{sponsor}', CAST(? AS jsonb)) AS TEXT) WHERE chunk_id=?",
            (json.dumps(sponsor, ensure_ascii=False), chunk),
        )


def source_choices(state: Any, source_id: str) -> dict[str, Any]:
    rows = state.rows(
        "SELECT needs_speakers, sponsors FROM media_sources WHERE source_id=?", (source_id,)
    )
    if not rows:
        return {"needs_speakers": False, "sponsors": "auto"}
    return {"needs_speakers": bool(rows[0]["needs_speakers"]), "sponsors": rows[0]["sponsors"]}


def choose_source(state: Any, source_id: str, values: dict[str, Any], actor: str) -> None:
    held = {**source_choices(state, source_id), **values}
    state.execute(
        "INSERT INTO media_sources(source_id, needs_speakers, sponsors, updated_by, updated_at) "
        "VALUES(?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
        "needs_speakers=excluded.needs_speakers, sponsors=excluded.sponsors, "
        "updated_by=excluded.updated_by, updated_at=excluded.updated_at",
        (source_id, int(bool(held["needs_speakers"])), held["sponsors"], actor, now()),
    )


def forget_gone(state: Any, source_id: str) -> list[str]:
    state.execute(
        "DELETE FROM chunk_places WHERE source_id=? AND NOT EXISTS "
        "(SELECT 1 FROM artifacts a WHERE a.id=chunk_places.artifact_id)",
        (source_id,),
    )
    rows = state.execute_returning(
        "DELETE FROM media_jobs WHERE source_id=? AND NOT EXISTS "
        "(SELECT 1 FROM artifacts a WHERE a.id=media_jobs.artifact_id) RETURNING content_id",
        (source_id,),
    )
    return orphans(state, {str(row["content_id"]) for row in rows})


def orphans(state: Any, contents: set[str]) -> list[str]:
    if not contents:
        return []
    held = {
        str(row["content_id"])
        for row in state.rows(
            "SELECT DISTINCT content_id FROM media_jobs WHERE content_id = ANY(?::text[])",
            (sorted(contents),),
        )
    }
    gone = sorted(contents - held)
    if gone:
        for table in ("media_parts", "media_marks"):
            state.execute(f"DELETE FROM {table} WHERE content_id = ANY(?::text[])", (gone,))
    return gone


def counts(state: Any, kb_id: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            "SELECT source_id, kind, state, COUNT(*) AS files, "
            "CAST(COALESCE(SUM(duration_ms), 0) AS BIGINT) AS duration_ms, "
            "CAST(COALESCE(SUM(pages), 0) AS BIGINT) AS pages, "
            "CAST(COALESCE(SUM(estimate_micros), 0) AS BIGINT) AS estimate_micros, "
            "CAST(COALESCE(SUM(spent_micros), 0) AS BIGINT) AS spent_micros "
            "FROM media_jobs WHERE kb_id=? GROUP BY source_id, kind, state ORDER BY 1, 2, 3",
            (kb_id,),
        )
    ]


def not_read(state: Any, source_id: str) -> dict[str, tuple[str, str]]:
    rows = state.rows(
        "SELECT relative_path, state, reason FROM media_jobs "
        "WHERE source_id=? AND state NOT IN (?, ?)",
        (source_id, READY, APPLIED),
    )
    return {str(r["relative_path"]): (str(r["state"]), str(r["reason"] or "")) for r in rows}


def lost_sources(state: Any) -> list[str]:
    for table in ("chunk_places", "media_sources"):
        state.execute(
            f"DELETE FROM {table} WHERE NOT EXISTS "
            f"(SELECT 1 FROM sources s WHERE s.id={table}.source_id)"
        )
    rows = state.execute_returning(
        "DELETE FROM media_jobs WHERE NOT EXISTS "
        "(SELECT 1 FROM sources s WHERE s.id=media_jobs.source_id) RETURNING content_id"
    )
    return orphans(state, {str(row["content_id"]) for row in rows})
