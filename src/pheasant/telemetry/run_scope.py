from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from pheasant.persistence.spend_book import Bucket


class WorkStopped(RuntimeError):
    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(message)


@dataclass
class RunScope:
    job_id: str
    buckets: tuple[Bucket, ...]
    verify: Callable[[Any], None]
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    stopped: WorkStopped | None = None
    calls: int = 0

    def stop(self, reason: str, message: str) -> WorkStopped:
        with self._lock:
            if self.stopped is None:
                self.stopped = WorkStopped(reason, message)
            return self.stopped

    def check(self) -> None:
        if self.stopped is not None:
            raise self.stopped

    def counted(self) -> None:
        with self._lock:
            self.calls += 1


_SCOPE: ContextVar[RunScope | None] = ContextVar("pheasant_run_scope", default=None)


def current() -> RunScope | None:
    return _SCOPE.get()


@contextmanager
def bind(scope: RunScope) -> Iterator[RunScope]:
    token = _SCOPE.set(scope)
    try:
        yield scope
    finally:
        _SCOPE.reset(token)
