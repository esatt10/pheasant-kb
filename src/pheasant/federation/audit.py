"""``live_calls``: one row per call to a live source, written off the request.

The request thread appends to a bounded buffer and a daemon thread writes it
every second (and at exit), the shape of the observation plane's hot tier: a
search never waits on this table, and under pressure the oldest unwritten rows
are dropped and counted rather than slowing a search. The question's text is
kept only where the interaction ledger keeps text (enabled, not redacted);
otherwise its sha256 alone says which calls asked the same thing.
"""

from __future__ import annotations

import atexit
import hashlib
import logging
import threading
import uuid
from collections import deque
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

#: Rows held for the writer before the oldest is dropped.
BUFFER = 5000
#: How long a row is kept.
RETENTION_DAYS = 30

_COLUMNS = (
    "id",
    "kb_id",
    "source_name",
    "action",
    "tool",
    "outcome",
    "results",
    "duration_ms",
    "error",
    "principal",
    "surface",
    "query_sha256",
    "query_text",
    "trace_id",
    "span_id",
    "started_at",
)
_INSERT = (
    f"INSERT INTO live_calls({', '.join(_COLUMNS)}) "
    f"VALUES({', '.join('?' for _ in _COLUMNS)}) ON CONFLICT(id) DO NOTHING"
)


class _Writer:
    def __init__(self) -> None:
        self._rows: deque[tuple[Any, tuple]] = deque(maxlen=BUFFER)
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.dropped = 0
        self._pruned_at: datetime | None = None

    def add(self, state: Any, row: tuple) -> None:
        with self._lock:
            if len(self._rows) == BUFFER:
                self.dropped += 1
            self._rows.append((state, row))
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="pheasant-live-audit", daemon=True
                )
                self._thread.start()

    def _run(self) -> None:
        while True:
            self._wake.wait(1.0)
            self._wake.clear()
            self.flush()

    def flush(self) -> int:
        with self._lock:
            pending = list(self._rows)
            self._rows.clear()
        written = 0
        for state, row in pending:
            try:
                state.execute(_INSERT, row)
                written += 1
            except Exception:  # best-effort: a lost audit row never fails a search
                logger.warning("could not record a live source call", exc_info=True)
        if pending:
            self._prune(pending[-1][0])
        return written

    def _prune(self, state: Any) -> None:
        now = datetime.now(UTC)
        if self._pruned_at and now - self._pruned_at < timedelta(hours=1):
            return
        self._pruned_at = now
        cutoff = (now - timedelta(days=RETENTION_DAYS)).isoformat(timespec="seconds")
        try:
            state.execute("DELETE FROM live_calls WHERE started_at < ?", (cutoff,))
        except Exception:
            logger.debug("could not prune live_calls", exc_info=True)


WRITER = _Writer()
atexit.register(WRITER.flush)


def keeps_text(config: Any) -> bool:
    ledger = getattr(getattr(config, "observability", None), "interactions", None)
    return bool(getattr(ledger, "enabled", False)) and not bool(
        getattr(ledger, "redact_text", False)
    )


def record(
    state: Any,
    config: Any,
    *,
    source: str,
    action: str,
    tool: str | None,
    outcome: str,
    results: int,
    duration_ms: float,
    error: str | None,
    query: str,
    trace_id: str | None,
    span_id: str | None,
) -> str:
    """Queue one call's row; its id."""

    from pheasant.security.identity import current_identity
    from pheasant.telemetry.usage import current_channel

    identity = current_identity()
    call_id = uuid.uuid4().hex
    row = (
        call_id,
        config.knowledge_base_id,
        source,
        action,
        tool,
        outcome,
        int(results),
        round(float(duration_ms), 3),
        (error or None) and str(error)[:500],
        identity.principal if identity else None,
        current_channel(),
        hashlib.sha256(query.encode("utf-8")).hexdigest() if query else None,
        query[:2000] if query and keeps_text(config) else None,
        trace_id,
        span_id,
        datetime.now(UTC).isoformat(timespec="milliseconds"),
    )
    WRITER.add(state, row)
    return call_id


def recent(state: Any, kb_id: str, source: str | None = None, limit: int = 50) -> list[dict]:
    """The latest calls, newest first (one source's, or every one)."""

    WRITER.flush()
    where, params = "kb_id=?", [kb_id]
    if source:
        where += " AND source_name=?"
        params.append(source)
    rows = state.rows(
        f"SELECT {', '.join(_COLUMNS)} FROM live_calls WHERE {where} "
        "ORDER BY started_at DESC LIMIT ?",
        (*params, max(1, min(int(limit), 500))),
    )
    return [dict(row) for row in rows]


def summary(state: Any, kb_id: str, source: str) -> dict[str, Any]:
    """One source's calls in the last day: count per outcome and the mean time."""

    WRITER.flush()
    since = (datetime.now(UTC) - timedelta(days=1)).isoformat(timespec="seconds")
    rows = state.rows(
        "SELECT outcome, COUNT(*) AS calls, AVG(duration_ms) AS mean_ms FROM live_calls "
        "WHERE kb_id=? AND source_name=? AND started_at >= ? GROUP BY outcome",
        (kb_id, source, since),
    )
    outcomes = {str(row["outcome"]): int(row["calls"]) for row in rows}
    total = sum(outcomes.values())
    mean = (
        sum(float(row["mean_ms"] or 0) * int(row["calls"]) for row in rows) / total
        if total
        else None
    )
    return {
        "calls_24h": total,
        "outcomes_24h": outcomes,
        "mean_ms_24h": round(mean, 1) if mean is not None else None,
    }
