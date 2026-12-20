from __future__ import annotations

import functools
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar

T = TypeVar("T")

WAIT_SLICE_SECONDS = 1.0


class Stopped(RuntimeError):  # noqa: N818 - named for the event, like SyncCancelled
    def __init__(self, requested_by: str = "", reason: str = "") -> None:
        self.requested_by = requested_by or "a caller"
        self.reason = reason or ""
        message = f"cancelled by {self.requested_by}"
        super().__init__(f"{message}: {self.reason}" if self.reason else message)


class StopSignal:
    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self.requested_by = ""
        self.reason = ""

    def set(self, requested_by: str = "", reason: str = "") -> bool:
        with self._lock:
            if self._event.is_set():
                return False
            self.requested_by = requested_by or "a caller"
            self.reason = reason or ""
            self._event.set()
            return True

    def is_set(self) -> bool:
        return self._event.is_set()

    def error(self) -> Stopped:
        return Stopped(self.requested_by, self.reason)

    def check(self) -> None:
        if self._event.is_set():
            raise self.error()

    def sleep(self, seconds: float) -> None:
        deadline = time.monotonic() + max(0.0, float(seconds))
        while True:
            self.check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            if self._event.wait(min(remaining, WAIT_SLICE_SECONDS)):
                self.check()


_CURRENT: ContextVar[StopSignal | None] = ContextVar("pheasant_stop_signal", default=None)


def current() -> StopSignal | None:
    return _CURRENT.get()


@contextmanager
def bound(signal: StopSignal | None) -> Iterator[StopSignal | None]:
    token = _CURRENT.set(signal)
    try:
        yield signal
    finally:
        _CURRENT.reset(token)


def stopping() -> bool:
    signal = _CURRENT.get()
    return signal is not None and signal.is_set()


def check() -> None:
    signal = _CURRENT.get()
    if signal is not None:
        signal.check()


def sleep(seconds: float) -> None:
    signal = _CURRENT.get()
    if signal is None:
        time.sleep(max(0.0, float(seconds)))
    else:
        signal.sleep(seconds)


def propagate(fn: Callable[..., T]) -> Callable[..., T]:
    signal = _CURRENT.get()
    if signal is None:
        return fn

    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> T:
        with bound(signal):
            return fn(*args, **kwargs)

    return run
