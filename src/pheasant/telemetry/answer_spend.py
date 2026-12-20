from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

DEFAULT_DEEP_ANSWER_LIMIT = 5.0
MAX_DEEP_ANSWER_LIMIT = 10_000.0
DEFAULT_DEEP_CONCURRENCY = 2
MAX_DEEP_CONCURRENCY = 64
WRAP_UP_SHARE = 0.95

_ACTIVE: ContextVar[AnswerSpend | None] = ContextVar("pheasant_answer_spend", default=None)


class AnswerSpend:
    def __init__(self, limit: float | None, *, enforced: bool, currency: str = "USD") -> None:
        self.limit = limit
        self.enforced = bool(enforced and limit is not None)
        self.currency = currency
        self._lock = threading.Lock()
        self._micros = 0
        self.calls = 0
        self.unpriced: set[str] = set()

    def add(self, micros: int | None, model: str | None) -> None:
        with self._lock:
            self.calls += 1
            if micros is None:
                self.unpriced.add(str(model or "unknown"))
            else:
                self._micros += int(micros)

    @property
    def spent(self) -> float:
        with self._lock:
            return self._micros / 1_000_000

    def share(self, projected: float = 0.0) -> float | None:
        if not self.enforced:
            return None
        if not self.limit:
            return 1.0
        return (self.spent + max(0.0, projected)) / float(self.limit)

    def wrap_up(self, projected: float = 0.0) -> bool:
        share = self.share(projected)
        return share is not None and share >= WRAP_UP_SHARE

    def reached(self) -> bool:
        share = self.share()
        return share is not None and share >= 1.0

    def money(self, amount: float | None = None) -> str:
        value = self.spent if amount is None else amount
        return f"{value:,.2f} {self.currency}" if self.currency != "USD" else f"${value:,.2f}"

    def summary(self) -> dict[str, Any]:
        return {
            "limit": self.limit,
            "spent": round(self.spent, 4),
            "currency": self.currency,
            "enforced": self.enforced,
            "calls": self.calls,
            "unpriced_models": sorted(self.unpriced),
        }


def current() -> AnswerSpend | None:
    return _ACTIVE.get()


def record(micros: int | None, model: str | None) -> None:
    active = _ACTIVE.get()
    if active is not None:
        active.add(micros, model)


@contextmanager
def scope(spend: AnswerSpend | None) -> Iterator[AnswerSpend | None]:
    token = _ACTIVE.set(spend)
    try:
        yield spend
    finally:
        _ACTIVE.reset(token)


def configured_limit(config: Any) -> float | None:
    models = getattr(config, "models", None)
    if models is None:
        return DEFAULT_DEEP_ANSWER_LIMIT
    value = getattr(models, "deep_answer_spend_limit", DEFAULT_DEEP_ANSWER_LIMIT)
    return None if value is None else float(value)


def effective_limit(config: Any, saved: dict[str, Any]) -> float | None:
    if "deep_answer_spend_limit" in saved:
        value = saved["deep_answer_spend_limit"]
        return None if value is None else float(value)
    return configured_limit(config)


def configured_concurrency(config: Any) -> int:
    latency = getattr(getattr(config, "assistant", None), "latency", None)
    value = getattr(latency, "max_concurrent_deep_answers", DEFAULT_DEEP_CONCURRENCY)
    return int(DEFAULT_DEEP_CONCURRENCY if value is None else value)


def effective_concurrency(config: Any, saved: dict[str, Any]) -> int:
    if saved.get("max_concurrent_deep_answers") is not None:
        return int(saved["max_concurrent_deep_answers"])
    return configured_concurrency(config)
