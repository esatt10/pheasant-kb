from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar


class DeadlineExceeded(TimeoutError): ...


_ACTIVE_DEADLINE: ContextVar[float | None] = ContextVar("pheasant_request_deadline", default=None)
_ACTIVE_BUDGET: ContextVar[RequestBudget | None] = ContextVar(
    "pheasant_request_budget", default=None
)


class RequestBudget:
    def __init__(self, seconds: float | None) -> None:
        self.started = time.monotonic()
        self.deadline = self.started + max(0.0, float(seconds)) if seconds else None
        self._timings: list[dict[str, object]] = []
        self._timings_lock = threading.Lock()

    def remaining(self) -> float | None:
        return None if self.deadline is None else max(0.0, self.deadline - time.monotonic())

    def check(self) -> None:
        remaining = self.remaining()
        if remaining is not None and remaining <= 0:
            raise DeadlineExceeded("assistant request deadline exceeded")

    def record_timing(self, stage: str, seconds: float, **attributes: object) -> None:
        item: dict[str, object] = {
            "stage": stage,
            "duration_seconds": max(0.0, float(seconds)),
        }
        item.update(attributes)
        with self._timings_lock:
            self._timings.append(item)

    def timings(self) -> list[dict[str, object]]:
        with self._timings_lock:
            return [dict(item) for item in self._timings]


def fast_budget(seconds: float = 2.0) -> RequestBudget:
    return RequestBudget(seconds)


@contextmanager
def activate(deadline: float | RequestBudget | None) -> Iterator[None]:
    budget = deadline if isinstance(deadline, RequestBudget) else None
    monotonic_deadline = budget.deadline if budget is not None else deadline
    deadline_token = _ACTIVE_DEADLINE.set(monotonic_deadline)
    budget_token = _ACTIVE_BUDGET.set(budget)
    try:
        yield
    finally:
        _ACTIVE_BUDGET.reset(budget_token)
        _ACTIVE_DEADLINE.reset(deadline_token)


@contextmanager
def tightened(seconds: float) -> Iterator[None]:
    held, wanted = _ACTIVE_DEADLINE.get(), time.monotonic() + max(0.0, float(seconds))
    token = _ACTIVE_DEADLINE.set(wanted if held is None else min(held, wanted))
    try:
        yield
    finally:
        _ACTIVE_DEADLINE.reset(token)


def remaining_seconds() -> float | None:
    deadline = _ACTIVE_DEADLINE.get()
    return None if deadline is None else max(0.0, deadline - time.monotonic())


def check_active() -> None:
    remaining = remaining_seconds()
    if remaining is not None and remaining <= 0:
        raise DeadlineExceeded("assistant request deadline exceeded")


def record_active_timing(stage: str, seconds: float, **attributes: object) -> None:
    budget = _ACTIVE_BUDGET.get()
    if budget is not None:
        budget.record_timing(stage, seconds, **attributes)
