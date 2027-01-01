from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from pheasant.stage_clock import stage

JUDGE, PLAN, LOOK, NAMES, CARD, ANSWER = "judge", "plan", "look", "names", "card", "answer"
PARTS = (JUDGE, PLAN, LOOK, NAMES, CARD, ANSWER)


class Took:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._spent: dict[str, float] = {}
        self._started = time.perf_counter()

    def add(self, part: str, seconds: float) -> None:
        with self._lock:
            self._spent[part] = self._spent.get(part, 0.0) + seconds

    def told(self) -> dict[str, int]:
        with self._lock:
            found = {part: round(spent * 1000) for part, spent in self._spent.items()}
        return {**found, "total": round((time.perf_counter() - self._started) * 1000)}


_NOW: ContextVar[Took | None] = ContextVar("agent_took", default=None)


@contextmanager
def clock() -> Iterator[Took]:
    took = Took()
    token = _NOW.set(took)
    try:
        yield took
    finally:
        _NOW.reset(token)


@contextmanager
def part(name: str) -> Iterator[None]:
    took = _NOW.get()
    if took is None:
        yield
        return
    started = time.perf_counter()
    try:
        with stage(name):
            yield
    finally:
        took.add(name, time.perf_counter() - started)
