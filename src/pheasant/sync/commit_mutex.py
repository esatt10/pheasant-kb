"""Time the outermost graph critical section separately from its queueing delay."""

from __future__ import annotations

import threading
import time
from typing import Any

from pheasant.telemetry.sync_trace import current


class CommitMutex:
    """Reentrant. Attribute contention by the holder seen at first contention.

    A waiter can encounter more than one holder. Do not turn source names into
    metric keys or claim to know the contribution of each intervening holder.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._depth = 0
        self._source: str | None = None
        self._start = 0.0

    def __enter__(self) -> CommitMutex:
        trace = current()
        started = time.monotonic()
        if not self._lock.acquire(blocking=False):
            holder = self._source
            self._lock.acquire()
            if trace is not None:
                kind = (
                    "unknown"
                    if not holder
                    else ("same_source" if trace.source_name == holder else "other_source")
                )
                trace.measure(f"mutex.wait_{kind}_seconds", time.monotonic() - started)
        if not self._depth:
            self._source = trace.source_name if trace else None
            self._start = time.monotonic()
        self._depth += 1
        return self

    def __exit__(self, *exc: Any) -> None:
        self._depth -= 1
        outer = not self._depth
        start = self._start
        if outer:
            self._source = None
        self._lock.release()
        if outer and (trace := current()) is not None:
            trace.measure("mutex.held_seconds", time.monotonic() - start)
