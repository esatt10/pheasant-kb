from __future__ import annotations

import atexit
import logging
import threading
import uuid
from collections import deque
from dataclasses import astuple, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

SCHEMA = """
-- How often each document is found, cited and opened (`persistence/document_uses.py`): the log,
-- kept for a year, and one total a day per document, kept for good.
CREATE TABLE IF NOT EXISTS document_uses (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  relative_path TEXT NOT NULL,
  artifact_id TEXT,
  kind TEXT NOT NULL,
  cited INTEGER NOT NULL DEFAULT 0,
  rank INTEGER,
  run_id TEXT,
  question TEXT,
  person TEXT,
  surface TEXT,
  used_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_document_uses_document
  ON document_uses(kb_id, source_id, relative_path, used_at);
CREATE INDEX IF NOT EXISTS idx_document_uses_run ON document_uses(run_id);
CREATE INDEX IF NOT EXISTS idx_document_uses_time ON document_uses(used_at);
CREATE TABLE IF NOT EXISTS document_use_daily (
  kb_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  relative_path TEXT NOT NULL,
  day TEXT NOT NULL,
  artifact_id TEXT,
  found INTEGER NOT NULL DEFAULT 0,
  cited INTEGER NOT NULL DEFAULT 0,
  opened INTEGER NOT NULL DEFAULT 0,
  last_found_at TEXT,
  last_cited_at TEXT,
  last_opened_at TEXT,
  PRIMARY KEY (kb_id, source_id, relative_path, day)
);
"""
REQUIRED_COLUMNS = {"document_uses": "used_at", "document_use_daily": "last_opened_at"}
SEARCH, ANSWER, OPENED = "search", "answer", "opened"
LOG_DAYS = 365
BUFFER = 20_000
FLUSH_SECONDS = 2.0
_COLUMNS = (
    *("id", "kb_id", "source_id", "relative_path", "artifact_id", "kind", "cited", "rank"),
    *("run_id", "question", "person", "surface", "used_at"),
)
_LOG = (
    f"INSERT INTO document_uses({', '.join(_COLUMNS)}) "
    f"VALUES({', '.join('?' for _ in _COLUMNS)}) ON CONFLICT(id) DO NOTHING"
)
_STAMPS = ("last_found_at", "last_cited_at", "last_opened_at")
_DAILY = (
    "INSERT INTO document_use_daily(kb_id, source_id, relative_path, day, artifact_id, "
    "found, cited, opened, last_found_at, last_cited_at, last_opened_at) "
    "VALUES(?,?,?,?,?,?,?,?,?,?,?) "
    "ON CONFLICT(kb_id, source_id, relative_path, day) DO UPDATE SET "
    + ", ".join(
        f"{name}=document_use_daily.{name}+excluded.{name}" for name in ("found", "cited", "opened")
    )
    + ", "
    + ", ".join(f"{name}=GREATEST(document_use_daily.{name}, excluded.{name})" for name in _STAMPS)
)


@dataclass(frozen=True)
class Use:
    kb_id: str
    source_id: str
    relative_path: str
    artifact_id: str | None
    kind: str
    cited: int
    rank: int | None
    run_id: str | None
    question: str | None
    person: str | None
    surface: str | None
    used_at: str


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _daily(uses: list[Use]) -> list[tuple[Any, ...]]:
    totals: dict[tuple[str, str, str, str], list[Any]] = {}
    for use in uses:
        key = (use.kb_id, use.source_id, use.relative_path, use.used_at[:10])
        held = totals.setdefault(key, [use.artifact_id, 0, 0, 0, None, None, None])
        counted = (use.kind != OPENED, bool(use.cited), use.kind == OPENED)
        for place, counts in enumerate(counted):
            if counts:
                held[1 + place] += 1
                held[4 + place] = max(held[4 + place] or "", use.used_at)
    return [(*key, *held) for key, held in sorted(totals.items())]


class _Writer:
    def __init__(self) -> None:
        self._waiting: deque[tuple[Any, Use]] = deque()
        self._lock = threading.Lock()
        self._writing = threading.Lock()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.dropped = 0

    def add(self, state: Any, uses: list[Use]) -> None:
        with self._lock:
            room = BUFFER - len(self._waiting)
            self.dropped += max(0, len(uses) - room)
            self._waiting.extend((state, use) for use in uses[: max(0, room)])
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="pheasant-document-uses", daemon=True
                )
                self._thread.start()

    def _run(self) -> None:
        while True:
            self._wake.wait(FLUSH_SECONDS)
            self.flush()

    def flush(self) -> None:
        with self._writing:
            with self._lock:
                waiting = list(self._waiting)
                self._waiting.clear()
            by_state: dict[int, tuple[Any, list[Use]]] = {}
            for state, use in waiting:
                by_state.setdefault(id(state), (state, []))[1].append(use)
            for state, uses in by_state.values():
                try:
                    write(state, uses)
                except Exception:
                    logger.warning("could not record %s document uses", len(uses), exc_info=True)


def write(state: Any, uses: list[Use]) -> None:
    from pheasant.persistence import workspace_scope

    with workspace_scope.system(), state.conn as conn:
        conn.executemany(_LOG, [(uuid.uuid4().hex, *astuple(use)) for use in uses])
        conn.executemany(_DAILY, _daily(uses))


def prune(state: Any) -> None:
    oldest = (datetime.now(UTC) - timedelta(days=LOG_DAYS)).isoformat(timespec="milliseconds")
    state.execute("DELETE FROM document_uses WHERE used_at < ?", (oldest,))


WRITER = _Writer()
atexit.register(WRITER.flush)
