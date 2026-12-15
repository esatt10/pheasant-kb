"""When each committed document crossed each stage of indexing.

One row per document a sync committed: when the change was seen, when its
task was queued, claimed by the indexer, started in a lane, when the document
was prepared, committed, and became visible to every search arm. The stage
durations are stored beside the timestamps, so a percentile is one
``percentile_cont`` over a column rather than arithmetic over text.

It answers the question the queue depth cannot: *where* a change spends its
time between someone saving it and someone finding it -- waiting for a lane,
preparing, committing, or embedding. Rows are never indexed, cited or
exported with a source, and are pruned after ``RETENTION_DAYS``.

``REQUIRED_COLUMNS`` joins `_migrate_postgres`'s map, so an upgraded region
gets the table (CLAUDE.md §6, the first trap).
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

TIMINGS_SCHEMA = """
-- One row per document a sync committed (`persistence/document_timings.py`).
CREATE TABLE IF NOT EXISTS document_timings (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  relative_path TEXT NOT NULL,
  task_id TEXT,
  mode TEXT,
  priority TEXT,
  change_seen_at TEXT,
  enqueued_at TEXT,
  claimed_at TEXT,
  started_at TEXT,
  prepared_at TEXT,
  committed_at TEXT NOT NULL,
  visible_at TEXT,
  queue_ms REAL,
  lane_wait_ms REAL,
  prepare_ms REAL,
  commit_ms REAL,
  visible_ms REAL,
  total_ms REAL
);
CREATE INDEX IF NOT EXISTS idx_document_timings_recent ON document_timings(kb_id, committed_at);
CREATE INDEX IF NOT EXISTS idx_document_timings_doc
  ON document_timings(kb_id, source_id, relative_path, committed_at);
"""

REQUIRED_COLUMNS = {"document_timings": "total_ms"}

RETENTION_DAYS = 14

#: The stages a summary reports, in the order a document crosses them.
STAGES = ("queue_ms", "lane_wait_ms", "prepare_ms", "commit_ms", "visible_ms", "total_ms")

STAGE_LABELS = {
    "queue_ms": "Queued, waiting for the indexer",
    "lane_wait_ms": "Claimed, waiting for a lane",
    "prepare_ms": "Reading and preparing",
    "commit_ms": "Committing",
    "visible_ms": "Embedding until searchable",
    "total_ms": "Change to searchable",
}


def stamp() -> str:
    """Now, to the millisecond, as every timestamp here is written."""

    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _ms(start: Any, end: Any) -> float | None:
    a, b = parse(start), parse(end)
    if a is None or b is None:
        return None
    return max(0.0, (b - a).total_seconds() * 1000.0)


def build_row(
    *,
    kb_id: str,
    source_id: str,
    relative_path: str,
    timing: dict[str, Any],
    prepared_at: str,
    committed_at: str,
    visible_at: str | None,
) -> dict[str, Any]:
    """One row, durations derived from whichever timestamps are known.

    A sync nobody queued (a standalone region, a CLI run) has no
    ``enqueued_at`` or ``claimed_at``: those stages are ``None``, never zero,
    and the total runs from the start of the sync.
    """

    seen = timing.get("change_seen_at") or timing.get("enqueued_at") or timing.get("started_at")
    enqueued = timing.get("enqueued_at")
    claimed = timing.get("claimed_at")
    started = timing.get("started_at") or claimed
    key = f"{kb_id}\0{source_id}\0{relative_path}\0{committed_at}\0{timing.get('task_id') or ''}"
    digest = hashlib.sha256(key.encode()).hexdigest()[:32]
    return {
        "id": digest,
        "kb_id": kb_id,
        "source_id": source_id,
        "relative_path": relative_path,
        "task_id": timing.get("task_id"),
        "mode": timing.get("mode"),
        "priority": timing.get("priority"),
        "change_seen_at": seen,
        "enqueued_at": enqueued,
        "claimed_at": claimed,
        "started_at": started,
        "prepared_at": prepared_at,
        "committed_at": committed_at,
        "visible_at": visible_at,
        "queue_ms": _ms(enqueued, claimed),
        "lane_wait_ms": _ms(claimed, started),
        "prepare_ms": _ms(started, prepared_at),
        "commit_ms": _ms(prepared_at, committed_at),
        "visible_ms": _ms(committed_at, visible_at),
        "total_ms": _ms(seen, visible_at or committed_at),
    }


_COLUMNS = (
    "id",
    "kb_id",
    "source_id",
    "relative_path",
    "task_id",
    "mode",
    "priority",
    "change_seen_at",
    "enqueued_at",
    "claimed_at",
    "started_at",
    "prepared_at",
    "committed_at",
    "visible_at",
    *STAGES,
)


def record(state: Any, rows: Iterable[dict[str, Any]]) -> int:
    """Write ``rows``; now and then prune what is past retention."""

    batch = [tuple(row.get(column) for column in _COLUMNS) for row in rows]
    if not batch:
        return 0
    placeholders = ",".join("?" for _ in _COLUMNS)
    state.conn.executemany(
        f"INSERT INTO document_timings({','.join(_COLUMNS)}) VALUES({placeholders}) "
        "ON CONFLICT(id) DO NOTHING",
        batch,
    )
    if random.random() < 0.02:  # noqa: S311 - a pruning cadence, not a secret
        cutoff = (datetime.now(UTC) - timedelta(days=RETENTION_DAYS)).isoformat()
        state.conn.execute("DELETE FROM document_timings WHERE committed_at < ?", (cutoff,))
    state.conn.commit()
    return len(batch)


def summary(
    state: Any,
    kb_id: str,
    *,
    hours: float = 24.0,
    sources: Iterable[str] | None = None,
) -> dict[str, Any]:
    """p50/p95/p99 per stage, for the knowledge base and per source.

    Over the documents committed in the last ``hours``, in ``sources`` when
    given (a pooled knowledge base sees only its own). A stage with no rows
    (nothing queued in a standalone region) reports ``None``, not zero.
    """

    since = (
        (datetime.now(UTC) - timedelta(hours=float(hours)))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
    where = ["kb_id = ?", "committed_at >= ?"]
    params: list[Any] = [kb_id, since]
    if sources is not None:
        names = sorted(set(sources))
        if not names:
            return {
                "knowledge_base": kb_id,
                "window_hours": float(hours),
                "since": since,
                "documents": 0,
                "last_visible_at": None,
                "stages": {},
                "sources": [],
            }
        where.append(f"source_id IN ({','.join('?' for _ in names)})")
        params.extend(names)
    stage_sql = ", ".join(
        f"percentile_cont(0.5) WITHIN GROUP (ORDER BY {s}) AS {s}_p50, "
        f"percentile_cont(0.95) WITHIN GROUP (ORDER BY {s}) AS {s}_p95, "
        f"percentile_cont(0.99) WITHIN GROUP (ORDER BY {s}) AS {s}_p99, "
        f"COUNT({s}) AS {s}_n"
        for s in STAGES
    )
    clause = " AND ".join(where)

    def shape(row: Any) -> dict[str, Any]:
        stages = {}
        for stage in STAGES:
            n = int(row[f"{stage}_n"] or 0)
            stages[stage] = {
                "label": STAGE_LABELS[stage],
                "count": n,
                **{
                    q: (
                        None
                        if n == 0 or row[f"{stage}_{q}"] is None
                        else round(float(row[f"{stage}_{q}"]), 1)
                    )
                    for q in ("p50", "p95", "p99")
                },
            }
        return stages

    overall = state.rows(
        f"SELECT COUNT(*) AS documents, MAX(visible_at) AS last_visible_at, {stage_sql} "
        f"FROM document_timings WHERE {clause}",
        tuple(params),
    )
    per_source = state.rows(
        f"SELECT source_id, COUNT(*) AS documents, MAX(visible_at) AS last_visible_at, {stage_sql} "
        f"FROM document_timings WHERE {clause} GROUP BY source_id ORDER BY source_id",
        tuple(params),
    )
    head = overall[0] if overall else None
    return {
        "knowledge_base": kb_id,
        "window_hours": float(hours),
        "since": since,
        "documents": int(head["documents"] or 0) if head else 0,
        "last_visible_at": head["last_visible_at"] if head else None,
        "stages": shape(head) if head and int(head["documents"] or 0) else {},
        "sources": [
            {
                "source": row["source_id"],
                "documents": int(row["documents"] or 0),
                "last_visible_at": row["last_visible_at"],
                "stages": shape(row),
            }
            for row in per_source
        ],
    }


def recent(
    state: Any, kb_id: str, *, limit: int = 50, sources: Iterable[str] | None = None
) -> list[dict[str, Any]]:
    """The latest committed documents with their stage timings, newest first."""

    where = "kb_id = ?"
    params: tuple[Any, ...] = (kb_id,)
    if sources is not None:
        names = sorted(set(sources))
        if not names:
            return []
        where += f" AND source_id IN ({','.join('?' for _ in names)})"
        params = (kb_id, *names)
    rows = state.rows(
        f"SELECT {','.join(_COLUMNS)} FROM document_timings WHERE {where} "
        "ORDER BY committed_at DESC LIMIT ?",
        (*params, max(1, min(int(limit), 500))),
    )
    return [{column: row[column] for column in _COLUMNS if column != "id"} for row in rows]


def visible_at_for(
    state: Any, kb_id: str, pairs: Iterable[tuple[str, str]]
) -> dict[tuple[str, str], str]:
    """The latest ``visible_at`` (else ``committed_at``) of each (source, path)."""

    wanted = sorted({(str(s), str(p)) for s, p in pairs if s and p})
    if not wanted:
        return {}
    found: dict[tuple[str, str], str] = {}
    for start in range(0, len(wanted), 100):
        chunk = wanted[start : start + 100]
        clause = " OR ".join("(source_id = ? AND relative_path = ?)" for _ in chunk)
        params: list[Any] = [kb_id]
        for source, path in chunk:
            params.extend((source, path))
        for row in state.rows(
            "SELECT source_id, relative_path, MAX(COALESCE(visible_at, committed_at)) AS at "
            f"FROM document_timings WHERE kb_id = ? AND ({clause}) "
            "GROUP BY source_id, relative_path",
            tuple(params),
        ):
            if row["at"]:
                found[(row["source_id"], row["relative_path"])] = str(row["at"])
    return found
