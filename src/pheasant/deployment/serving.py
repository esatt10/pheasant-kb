from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable

logger = logging.getLogger(__name__)

ALWAYS_ALLOWED: frozenset[str] = frozenset({"/health", "/ready", "/metrics"})

RETRY_AFTER_SECONDS = 1


class ConcurrencyLimiter:
    def __init__(self, limit: int, *, exempt: Iterable[str] = ALWAYS_ALLOWED) -> None:
        self.limit = max(0, int(limit))
        self.exempt = frozenset(exempt)
        self._lock = threading.Lock()
        self._inflight = 0
        self.shed_total = 0
        self.peak_inflight = 0

    @property
    def enabled(self) -> bool:
        return self.limit > 0

    @property
    def inflight(self) -> int:
        with self._lock:
            return self._inflight

    @property
    def capacity_remaining(self) -> int:
        with self._lock:
            return max(0, self.limit - self._inflight) if self.enabled else 0

    def is_exempt(self, path: str) -> bool:
        return path in self.exempt

    def acquire(self, path: str) -> bool:
        if not self.enabled or self.is_exempt(path):
            return True
        with self._lock:
            if self._inflight >= self.limit:
                self.shed_total += 1
                return False
            self._inflight += 1
            self.peak_inflight = max(self.peak_inflight, self._inflight)
            return True

    def release(self, path: str) -> None:
        if not self.enabled or self.is_exempt(path):
            return
        with self._lock:
            self._inflight = max(0, self._inflight - 1)


class DrainState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._draining_since: float | None = None

    @property
    def draining(self) -> bool:
        with self._lock:
            return self._draining_since is not None

    @property
    def draining_for(self) -> float:
        with self._lock:
            if self._draining_since is None:
                return 0.0
            return max(0.0, time.monotonic() - self._draining_since)

    def begin(self) -> bool:
        with self._lock:
            if self._draining_since is not None:
                return False
            self._draining_since = time.monotonic()
            return True

    def reset(self) -> None:
        with self._lock:
            self._draining_since = None


def _defer(seconds: float, callback) -> None:
    timer = threading.Timer(seconds, callback)
    timer.daemon = True
    timer.start()


def install_drain_handler(
    state: DrainState,
    drain_seconds: float,
    *,
    signals: Iterable[int] | None = None,
    defer=_defer,
) -> None:
    import signal as signal_module

    targets = list(signals) if signals is not None else [signal_module.SIGTERM]
    for number in targets:
        previous = signal_module.getsignal(number)

        def chain(signum, frame, _previous):  # type: ignore[no-untyped-def]
            if callable(_previous):
                _previous(signum, frame)
            elif _previous == signal_module.SIG_DFL:  # pragma: no cover - no server attached
                signal_module.signal(signum, signal_module.SIG_DFL)
                signal_module.raise_signal(signum)

        def handler(signum, frame, _previous=previous):  # type: ignore[no-untyped-def]
            first = state.begin()
            if first and drain_seconds > 0:
                logger.info(
                    "SIGTERM: reporting not-ready and draining for %.0fs before shutdown",
                    drain_seconds,
                )
                defer(drain_seconds, lambda: chain(signum, frame, _previous))
                return
            if not first:
                logger.info("second termination signal: shutting down without draining")
            chain(signum, frame, _previous)

        signal_module.signal(number, handler)
