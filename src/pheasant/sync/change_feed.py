"""What the knowledge base changed, read once by each consumer that cares.

Every finished sync already writes a `sync_events` row, and its id is in write
order (`StateStore.new_sync_event_id`). The change feed is a cursor over those
rows per *consumer*: a watched question re-checks its answer, a knowledge gap
re-asks its question, and each keeps its own place in `change_cursors`, so one
consumer's slow pass never holds back another's.

Why read the events rather than hook the engine: the engine runs in the
indexer, often in a child process, while the work a change sets off (asking a
question again) belongs where answers are made. A row in the database is the
one thing both sides already share, it survives a restart, and a consumer that
was down when the sync finished still sees it.

The cursor is ``(finished_at, id)``. ``finished_at`` has one-second resolution,
so the id breaks a tie inside a second; a pre-ordered id (a uuid from an old
row) can sort out of write order inside that second, which costs at most one
event read twice or late, never one skipped for good, because a consumer here
re-checks state rather than applying deltas.

A consumer with no cursor starts at the newest event rather than replaying the
whole history: a feature switched on today owes nothing to last year's syncs.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

#: Events read in one pass. A consumer re-checks state rather than replaying
#: each event, so a burst of syncs is one pass's worth of work, not N.
BATCH = 500


@dataclass(frozen=True)
class Change:
    """One finished sync, as a consumer reads it."""

    id: str
    source_id: str | None
    status: str
    finished_at: str
    details: dict[str, Any]

    @property
    def changed_content(self) -> bool:
        """Whether the sync indexed or removed anything.

        A sync that read every item and found each unchanged records zero of
        both, and nothing a consumer could re-check has moved. An event that
        does not say (an older row, another writer) counts as a change, because
        a needless re-check costs one search and a missed one costs a stale
        answer.
        """

        details = self.details or {}
        if "indexed_artifacts" not in details and "removed_artifacts" not in details:
            return True
        return bool(details.get("indexed_artifacts") or details.get("removed_artifacts"))


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def position(state: Any, kb_id: str, consumer: str) -> tuple[str, str] | None:
    rows = state.rows(
        "SELECT position_at, position_id FROM change_cursors WHERE consumer=? AND kb_id=?",
        (consumer, kb_id),
    )
    if not rows:
        return None
    return str(rows[0]["position_at"] or ""), str(rows[0]["position_id"] or "")


def latest(state: Any) -> tuple[str, str] | None:
    rows = state.rows(
        "SELECT finished_at, id FROM sync_events WHERE event_type='sync.completed' "
        "AND finished_at IS NOT NULL ORDER BY finished_at DESC, id DESC LIMIT 1"
    )
    if not rows:
        return None
    return str(rows[0]["finished_at"]), str(rows[0]["id"])


def advance(state: Any, kb_id: str, consumer: str, to: tuple[str, str]) -> None:
    """Move a consumer's cursor. Never backwards: two replicas may both try."""

    at, event_id = to
    state.execute(
        "INSERT INTO change_cursors(consumer, kb_id, position_at, position_id, updated_at) "
        "VALUES(?,?,?,?,?) ON CONFLICT(consumer, kb_id) DO UPDATE SET "
        "position_at=excluded.position_at, position_id=excluded.position_id, "
        "updated_at=excluded.updated_at "
        "WHERE change_cursors.position_at < excluded.position_at "
        "OR (change_cursors.position_at = excluded.position_at "
        "AND change_cursors.position_id < excluded.position_id)",
        (consumer, kb_id, at, event_id, _now()),
    )


def pending(state: Any, kb_id: str, consumer: str, *, limit: int = BATCH) -> list[Change]:
    """Changes after this consumer's cursor, oldest first.

    A consumer with no cursor is placed at the newest event and sees nothing
    this time: it starts from now.
    """

    cursor = position(state, kb_id, consumer)
    if cursor is None:
        newest = latest(state)
        advance(state, kb_id, consumer, newest or (_now(), ""))
        return []
    at, event_id = cursor
    rows = state.rows(
        "SELECT id, source_id, status, finished_at, details_json FROM sync_events "
        "WHERE event_type='sync.completed' AND finished_at IS NOT NULL "
        "AND (finished_at > ? OR (finished_at = ? AND id > ?)) "
        "ORDER BY finished_at, id LIMIT ?",
        (at, at, event_id, limit),
    )
    changes = []
    for row in rows:
        try:
            details = json.loads(row["details_json"] or "{}")
        except ValueError:
            details = {}
        changes.append(
            Change(
                id=str(row["id"]),
                source_id=row["source_id"],
                status=str(row["status"]),
                finished_at=str(row["finished_at"]),
                details=details if isinstance(details, dict) else {},
            )
        )
    return changes


#: A consumer is told what changed and answers whether it finished; the cursor
#: moves only past a pass that returned without raising.
Consumer = Callable[[list[Change]], None]


class Runner:
    """Drains the feed for each registered consumer, one replica at a time.

    ``lease`` is anything with ``try_acquire()``/``release()`` (a
    `sync.locks.SourceLease`), so N api replicas run one pass rather than N.
    Each consumer's failure is logged and leaves its cursor where it was; the
    next tick tries the same events again.
    """

    def __init__(
        self,
        state: Any,
        kb_id: str,
        *,
        lease: Any = None,
        interval_seconds: float = 15.0,
    ):
        self.state = state
        self.kb_id = kb_id
        self.lease = lease
        self.interval_seconds = interval_seconds
        self._consumers: dict[str, Consumer] = {}

    def register(self, name: str, consumer: Consumer) -> None:
        self._consumers[name] = consumer

    def tick(self) -> dict[str, int]:
        """One pass over every consumer. Returns events handed to each."""

        if self.lease is not None and not self.lease.try_acquire():
            return {}
        handed: dict[str, int] = {}
        for name, consumer in list(self._consumers.items()):
            try:
                changes = pending(self.state, self.kb_id, name)
                if not changes:
                    handed[name] = 0
                    continue
                consumer(changes)
                last = changes[-1]
                advance(self.state, self.kb_id, name, (last.finished_at, last.id))
                handed[name] = len(changes)
            except Exception as exc:  # pragma: no cover - logged, retried next tick
                logger.warning("change feed consumer %s failed: %s", name, exc)
        return handed

    def run(self, stop: threading.Event) -> None:
        try:
            while not stop.wait(self.interval_seconds):
                self.tick()
        finally:
            if self.lease is not None:
                self.lease.release()
