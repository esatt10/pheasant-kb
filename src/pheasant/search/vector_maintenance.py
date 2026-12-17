"""Serialize Lance maintenance across writers without locking source commits."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from pheasant.search import vector_ann

logger = logging.getLogger(__name__)


class Maintenance:
    """One running and at most one queued pass per store.

    Use a separate thread so the lock never borrows a caller's transaction.
    Each pass opens a fresh handle after acquiring the database lock. A
    competing process waits here, outside the ordinary publication path.
    """

    def __init__(self, state: Any, store: Any):
        self.state = state
        self.store = store
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lance-upkeep")
        self._lock = threading.Lock()
        self._queued: Future[bool] | None = None

    def close(self) -> None:
        self._pool.shutdown()

    def request(self) -> Future[bool]:
        with self._lock:
            if self._queued is None or self._queued.running() or self._queued.done():
                self._queued = self._pool.submit(self._run)
            return self._queued

    def _run(self) -> bool:
        store = self.store
        try:
            with self.state.conn:
                self.state.rows(
                    "SELECT pg_advisory_xact_lock(hashtextextended(?, 0))",
                    (f"pheasant:lance:{store.location.rstrip('/')}:{store.TABLE}",),
                )
                table = store._database().open_table(store.TABLE)
                store._compact(table)
                return vector_ann.reconcile(table, store.settings) != "failed"
        except Exception:  # noqa: BLE001 - a failed refresh must leave exact search available
            logger.warning("Lance maintenance deferred", exc_info=True)
            return False
