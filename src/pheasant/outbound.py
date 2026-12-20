from __future__ import annotations

import contextlib
import random
import threading
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pheasant import request_budget

T = TypeVar("T")

FAILURES_TO_OPEN = 3
COOL_OFF_SECONDS = 5.0
MAX_COOL_OFF_SECONDS = 120.0
DEFAULT_CONCURRENCY = 4
PROCESS_CONCURRENCY = 32
MIN_CALL_SECONDS = 0.25
RETRY_BASE_SECONDS = 0.4
MAX_RETRY_AFTER_SECONDS = 5.0

REASONS = ("circuit_open", "busy", "budget", "deadline")


class OutboundRefused(RuntimeError):
    def __init__(self, destination: str, reason: str) -> None:
        super().__init__(f"{destination}: {reason}")
        self.destination = destination
        self.reason = reason


class Transient(RuntimeError):
    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass
class Breaker:
    destination: str
    failures: int = 0
    opened_at: float | None = None
    cool_off: float = COOL_OFF_SECONDS
    probing: bool = False
    opened_total: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def state(self, now: float | None = None) -> str:
        if self.opened_at is None:
            return "closed"
        now = time.monotonic() if now is None else now
        return "half_open" if now - self.opened_at >= self.cool_off else "open"

    def admit(self) -> bool:
        with self.lock:
            state = self.state()
            if state == "closed":
                return True
            if state == "half_open" and not self.probing:
                self.probing = True
                return True
            return False

    def succeeded(self) -> None:
        with self.lock:
            self.failures = 0
            self.opened_at = None
            self.cool_off = COOL_OFF_SECONDS
            self.probing = False

    def failed(self) -> None:
        with self.lock:
            if self.probing:
                self.probing = False
                self.opened_at = time.monotonic()
                self.cool_off = min(self.cool_off * 2, MAX_COOL_OFF_SECONDS)
                self.opened_total += 1
                return
            self.failures += 1
            if self.opened_at is None and self.failures >= FAILURES_TO_OPEN:
                self.opened_at = time.monotonic()
                self.opened_total += 1

    def released(self) -> None:
        with self.lock:
            self.probing = False

    def snapshot(self) -> dict[str, Any]:
        return {
            "destination": self.destination,
            "state": self.state(),
            "failures": self.failures,
            "opened": self.opened_total,
        }


@dataclass
class Budget:
    calls: int
    seconds: float
    started: float = field(default_factory=time.monotonic)
    used: int = 0
    refused: dict[str, int] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def remaining_seconds(self) -> float:
        return self.seconds - (time.monotonic() - self.started)

    def take(self) -> bool:
        with self.lock:
            if self.used >= self.calls or self.remaining_seconds() <= MIN_CALL_SECONDS:
                return False
            self.used += 1
            return True

    def note(self, reason: str) -> None:
        with self.lock:
            self.refused[reason] = self.refused.get(reason, 0) + 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "calls": self.used,
            "max_calls": self.calls,
            "seconds": round(time.monotonic() - self.started, 3),
            "max_seconds": self.seconds,
            "refused": dict(self.refused),
        }


_BUDGET: ContextVar[Budget | None] = ContextVar("pheasant_outbound_budget", default=None)


class Gate:
    def __init__(self, *, process_cap: int = PROCESS_CONCURRENCY) -> None:
        self._lock = threading.Lock()
        self._breakers: dict[str, Breaker] = {}
        self._in_flight: dict[str, int] = {}
        self._total = 0
        self.process_cap = process_cap

    def breaker(self, destination: str) -> Breaker:
        with self._lock:
            found = self._breakers.get(destination)
            if found is None:
                found = self._breakers[destination] = Breaker(destination)
            return found

    def _enter(self, destination: str, cap: int) -> bool:
        with self._lock:
            if self._total >= self.process_cap or self._in_flight.get(destination, 0) >= cap:
                return False
            self._in_flight[destination] = self._in_flight.get(destination, 0) + 1
            self._total += 1
            return True

    def _leave(self, destination: str) -> None:
        with self._lock:
            self._in_flight[destination] = max(0, self._in_flight.get(destination, 1) - 1)
            self._total = max(0, self._total - 1)

    def states(self, prefix: str = "") -> list[dict[str, Any]]:
        with self._lock:
            breakers = [b for d, b in sorted(self._breakers.items()) if d.startswith(prefix)]
        return [b.snapshot() for b in breakers]

    def open_destinations(self) -> list[str]:
        return [s["destination"] for s in self.states() if s["state"] != "closed"]

    def reset(self) -> None:
        with self._lock:
            self._breakers.clear()
            self._in_flight.clear()
            self._total = 0

    def call(
        self,
        destination: str,
        fn: Callable[[float], T],
        *,
        timeout: float,
        cap: int = DEFAULT_CONCURRENCY,
        retries: int = 1,
        transient: Callable[[BaseException], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> T:
        budget = _BUDGET.get()
        breaker = self.breaker(destination)
        attempt = 0
        while True:
            seconds = _allowed(timeout, budget)
            if seconds is None:
                reason = "deadline" if budget is None or budget.calls > budget.used else "budget"
                if budget is not None:
                    budget.note(reason)
                raise OutboundRefused(destination, reason)
            if budget is not None and not budget.take():
                budget.note("budget")
                raise OutboundRefused(destination, "budget")
            if not breaker.admit():
                if budget is not None:
                    budget.note("circuit_open")
                raise OutboundRefused(destination, "circuit_open")
            if not self._enter(destination, cap):
                breaker.released()
                if budget is not None:
                    budget.note("busy")
                raise OutboundRefused(destination, "busy")
            try:
                result = fn(seconds)
            except BaseException as error:  # noqa: BLE001 - classified below
                self._leave(destination)
                if not _is_transient(error, transient):
                    breaker.released()
                    raise
                breaker.failed()
                attempt += 1
                wait = _retry_wait(error, attempt)
                left = _allowed(timeout, budget)
                if attempt > retries or left is None or wait + MIN_CALL_SECONDS > left:
                    raise
                if breaker.state() == "open":
                    raise
                sleep(wait)
                continue
            self._leave(destination)
            breaker.succeeded()
            return result


def _allowed(timeout: float, budget: Budget | None) -> float | None:
    seconds = float(timeout)
    remaining = request_budget.remaining_seconds()
    if remaining is not None:
        seconds = min(seconds, remaining)
    if budget is not None:
        seconds = min(seconds, budget.remaining_seconds())
    return seconds if seconds >= MIN_CALL_SECONDS else None


def _is_transient(error: BaseException, classify: Callable[[BaseException], bool] | None) -> bool:
    if isinstance(error, OutboundRefused):
        return False
    if isinstance(error, (Transient, TimeoutError, ConnectionError)):
        return True
    return bool(classify and classify(error))


def _retry_wait(error: BaseException, attempt: int) -> float:
    after = getattr(error, "retry_after", None)
    if isinstance(after, (int, float)) and after > 0:
        return min(float(after), MAX_RETRY_AFTER_SECONDS)
    return random.uniform(0, RETRY_BASE_SECONDS * (2 ** (attempt - 1)))  # noqa: S311


@contextlib.contextmanager
def budget(calls: int, seconds: float) -> Iterator[Budget]:
    opened = Budget(calls=max(0, int(calls)), seconds=max(0.0, float(seconds)))
    token = _BUDGET.set(opened)
    try:
        yield opened
    finally:
        _BUDGET.reset(token)


def active_budget() -> Budget | None:
    return _BUDGET.get()


def bind(current: Budget | None) -> contextlib.AbstractContextManager[None]:
    @contextlib.contextmanager
    def _bound() -> Iterator[None]:
        token = _BUDGET.set(current)
        try:
            yield
        finally:
            _BUDGET.reset(token)

    return _bound()


GATE = Gate()


def call(destination: str, fn: Callable[[float], T], **kwargs: Any) -> T:
    return GATE.call(destination, fn, **kwargs)
