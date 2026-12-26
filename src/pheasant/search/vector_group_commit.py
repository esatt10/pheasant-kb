from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

MAX_ROWS = 2048
MAX_DELAY_SECONDS = 0.25
BACKLOG_LIMIT = 50_000


class GroupCommit:
    def __init__(
        self,
        store: Any,
        *,
        max_rows: int = MAX_ROWS,
        max_delay: float = MAX_DELAY_SECONDS,
        backlog_limit: int | None = BACKLOG_LIMIT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.store = store
        self.max_rows = max(1, int(max_rows))
        self.max_delay = float(max_delay)
        self.backlog_limit = backlog_limit
        self.clock = clock
        self._rows: dict[str, tuple[list[float], dict[str, Any]]] = {}
        self._first: float | None = None
        self.commits = 0
        self.rows_committed = 0
        self.refreshes = 0

    def __len__(self) -> int:
        return len(self._rows)

    def held(self, chunk_ids: list[str]) -> set[str]:
        return {one for one in chunk_ids if one in self._rows}

    def add(
        self, chunk_ids: list[str], vectors: list[list[float]], payloads: list[dict[str, Any]]
    ) -> None:
        if not chunk_ids:
            return
        if self._first is None:
            self._first = self.clock()
        for chunk_id, vector, payload in zip(chunk_ids, vectors, payloads, strict=True):
            self._rows.pop(chunk_id, None)
            self._rows[chunk_id] = (vector, payload)
        if len(self._rows) >= self.max_rows or self.clock() - self._first >= self.max_delay:
            self.commit()

    def commit(self) -> int:
        if not self._rows:
            return 0
        rows, self._rows, self._first = self._rows, {}, None
        ids = list(rows)
        try:
            self.store.upsert(ids, [rows[i][0] for i in ids], [rows[i][1] for i in ids])
        except BaseException:
            rows.update(self._rows)
            self._rows, self._first = rows, self.clock()
            raise
        self.commits += 1
        self.rows_committed += len(ids)
        self._backpressure()
        return len(ids)

    def _backpressure(self) -> None:
        backlog = getattr(self.store, "index_backlog", None)
        if self.backlog_limit is None or not callable(backlog):
            return
        try:
            uncovered = backlog()
        except Exception:  # noqa: BLE001 - a hint, never a failed write
            logger.debug("vector index backlog unavailable", exc_info=True)
            return
        if uncovered is None or uncovered <= self.backlog_limit:
            return
        started = time.monotonic()
        actor = getattr(self.store, "maintenance", None)
        if actor is None:
            self.store.flush()
        elif not actor.request().result():
            return
        try:
            remaining = backlog()
        except Exception:  # noqa: BLE001 - the group was already committed
            logger.debug("vector refresh coverage unavailable", exc_info=True)
            return
        if remaining is None or remaining > self.backlog_limit:
            return
        self.refreshes += 1
        logger.info(
            "Vector index covered %d uncovered rows before more writes (%.1fs)",
            uncovered,
            time.monotonic() - started,
        )

    def stats(self) -> dict[str, int]:
        return {
            "held": len(self._rows),
            "commits": self.commits,
            "rows": self.rows_committed,
            "refreshes": self.refreshes,
        }
