from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager

SHARD_THRESHOLD = 0.8

WINDOW_SECONDS = 300.0

MINIMUM_WINDOW_SECONDS = 60.0


class CommitAuthorityMeter:
    def __init__(
        self,
        *,
        window_seconds: float = WINDOW_SECONDS,
        minimum_seconds: float = MINIMUM_WINDOW_SECONDS,
        clock: object | None = None,
    ) -> None:
        self.window = float(window_seconds)
        self.minimum = float(minimum_seconds)
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._spans: deque[tuple[float, float]] = deque()
        self._started_at = float(self._clock())
        self._open: dict[int, float] = {}

    @contextmanager
    def busy(self) -> Iterator[None]:
        key = threading.get_ident()
        started = float(self._clock())
        with self._lock:
            nested = key in self._open
            if not nested:
                self._open[key] = started
        try:
            yield
        finally:
            if not nested:
                with self._lock:
                    opened = self._open.pop(key, started)
                    self._spans.append((opened, float(self._clock())))
                    self._trim()

    def _trim(self) -> None:
        horizon = float(self._clock()) - self.window
        while self._spans and self._spans[0][1] <= horizon:
            self._spans.popleft()

    def saturation(self) -> float | None:
        now = float(self._clock())
        with self._lock:
            self._trim()
            horizon = now - self.window
            spans = [(max(start, horizon), end) for start, end in self._spans if end > horizon]
            spans.extend((max(start, horizon), now) for start in self._open.values())
            observed = min(self.window, now - self._started_at)
        if observed < self.minimum:
            return None
        return round(min(1.0, _merged_seconds(spans) / observed), 4)


def _merged_seconds(spans: list[tuple[float, float]]) -> float:
    total = 0.0
    end_of_run = None
    for start, end in sorted(spans):
        if end <= start:
            continue
        if end_of_run is None or start > end_of_run:
            total += end - start
            end_of_run = end
        elif end > end_of_run:
            total += end - end_of_run
            end_of_run = end
    return total
