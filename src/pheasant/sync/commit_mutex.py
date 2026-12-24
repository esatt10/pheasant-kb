from __future__ import annotations

import threading
import time
from typing import Any

from pheasant.telemetry.sync_trace import SyncTrace, current

WAIT_SECONDS = 5.0


class CommitMutex:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._depth = 0
        self._source: str | None = None
        self._start = 0.0
        self._holder: SyncTrace | None = None
        self._turns = 0

    def __enter__(self) -> CommitMutex:
        trace = current()
        started = time.monotonic()
        if not self._lock.acquire(blocking=False):
            holder = self._source
            self._wait(trace)
            if trace is not None:
                kind = (
                    "unknown"
                    if not holder
                    else ("same_source" if trace.source_name == holder else "other_source")
                )
                trace.measure(f"mutex.wait_{kind}_seconds", time.monotonic() - started)
        if not self._depth:
            self._source = trace.source_name if trace else None
            self._holder = trace
            self._turns += 1
            self._start = time.monotonic()
        self._depth += 1
        return self

    def _wait(self, trace: SyncTrace | None) -> None:
        seen = self._moved()
        while not self._lock.acquire(timeout=WAIT_SECONDS):
            moved = self._moved()
            if trace is not None and moved != seen:
                trace.beat()
            seen = moved

    def _moved(self) -> tuple[int, float]:
        holder = self._holder
        return self._turns, holder.active if holder is not None else 0.0

    def __exit__(self, *exc: Any) -> None:
        self._depth -= 1
        outer = not self._depth
        start = self._start
        if outer:
            self._source = self._holder = None
        self._lock.release()
        if outer and (trace := current()) is not None:
            trace.measure("mutex.held_seconds", time.monotonic() - start)
