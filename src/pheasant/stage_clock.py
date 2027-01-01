from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

FIRST_PASSAGES, FIRST_WORDS = "first_passages", "first_words"
MOST_STAGES = 60
CUT_OFF = "cut_off"


class Span:
    __slots__ = (
        "cached",
        "calls",
        "ended",
        "input",
        "lock",
        "models",
        "name",
        "outcome",
        "output",
        "started",
        "within",
    )

    def __init__(self, name: str, within: str | None, started: float) -> None:
        self.name = name
        self.within = within
        self.started = started
        self.ended: float | None = None
        self.outcome: str | None = None
        self.calls = self.input = self.cached = self.output = 0
        self.models: list[str] = []
        self.lock = threading.Lock()

    def called(self, model: str | None) -> None:
        with self.lock:
            self.calls += 1
            if model and model not in self.models:
                self.models.append(model)

    def used(self, given: int, cached: int, written: int) -> None:
        with self.lock:
            self.input += given
            self.cached += cached
            self.output += written

    def told(self, origin: float, now: float) -> dict[str, Any]:
        ended = now if self.ended is None else self.ended
        said: dict[str, Any] = {
            "stage": self.name,
            "start_ms": _ms(self.started - origin),
            "ms": _ms(ended - self.started),
        }
        if self.within:
            said["within"] = self.within
        if self.outcome:
            said["outcome"] = self.outcome
        if self.calls:
            said["model"] = ", ".join(self.models) or None
            said["model_calls"] = self.calls
            said["input_tokens"] = self.input
            said["cached_input_tokens"] = self.cached
            said["uncached_input_tokens"] = max(0, self.input - self.cached)
            said["output_tokens"] = self.output
        return said


def _ms(seconds: float) -> float:
    return round(max(0.0, seconds) * 1000.0, 1)


def covered(spans: list[tuple[float, float]]) -> float:
    total, reached = 0.0, float("-inf")
    for start, end in sorted(spans):
        if end <= reached:
            continue
        total += end - max(start, reached)
        reached = end
    return total


class StageClock:
    def __init__(self, started: float | None = None) -> None:
        self.started = time.perf_counter() if started is None else started
        self._lock = threading.Lock()
        self._spans: list[Span] = []
        self._marks: dict[str, float] = {}
        self._dropped = 0

    def open(self, name: str, within: str | None = None) -> Span:
        span = Span(name, within, time.perf_counter())
        with self._lock:
            if len(self._spans) < MOST_STAGES or within is None:
                self._spans.append(span)
            else:
                self._dropped += 1
        return span

    def add(self, name: str, seconds: float, within: str | None = None) -> None:
        span = self.open(name, within)
        span.started, span.ended = span.started - max(0.0, seconds), span.started

    def mark(self, name: str) -> None:
        with self._lock:
            self._marks.setdefault(name, time.perf_counter() - self.started)

    def report(self) -> dict[str, Any]:
        now = time.perf_counter()
        with self._lock:
            spans, marks = list(self._spans), dict(self._marks)
        total = now - self.started
        named = min(
            total,
            covered(
                [
                    (max(one.started, self.started), now if one.ended is None else one.ended)
                    for one in spans
                    if one.within is None
                ]
            ),
        )
        rest = max(0.0, total - named)
        said: dict[str, Any] = {
            "total_ms": _ms(total),
            "named_ms": _ms(named),
            "unnamed_ms": _ms(rest),
            "unnamed_share": round(rest / total, 4) if total > 0 else 0.0,
            "stages": [
                one.told(self.started, now) for one in sorted(spans, key=lambda s: s.started)
            ],
        }
        for name in (FIRST_PASSAGES, FIRST_WORDS):
            if name in marks:
                said[f"{name}_ms"] = _ms(marks[name])
        return said


_CLOCK: ContextVar[StageClock | None] = ContextVar("pheasant_stage_clock", default=None)
_SPAN: ContextVar[Span | None] = ContextVar("pheasant_stage_span", default=None)


@contextmanager
def clocked(started: float | None = None) -> Iterator[StageClock]:
    clock = StageClock(started)
    held, span = _CLOCK.set(clock), _SPAN.set(None)
    try:
        yield clock
    finally:
        _SPAN.reset(span)
        _CLOCK.reset(held)


@contextmanager
def unclocked() -> Iterator[None]:
    held, span = _CLOCK.set(None), _SPAN.set(None)
    try:
        yield
    finally:
        _SPAN.reset(span)
        _CLOCK.reset(held)


def current() -> StageClock | None:
    return _CLOCK.get()


@contextmanager
def stage(name: str) -> Iterator[Span | None]:
    clock = _CLOCK.get()
    if clock is None:
        yield None
        return
    outer = _SPAN.get()
    span = clock.open(name, outer.name if outer is not None else None)
    held = _SPAN.set(span)
    try:
        yield span
    finally:
        span.ended = time.perf_counter()
        _SPAN.reset(held)


def staged(name: str, run: Callable[..., Any]) -> Callable[..., Any]:
    def timed(*args: Any, **kwargs: Any) -> Any:
        with stage(name):
            return run(*args, **kwargs)

    return timed


def mark(name: str) -> None:
    if (clock := _CLOCK.get()) is not None:
        clock.mark(name)


def cut_off() -> None:
    if (span := _SPAN.get()) is not None:
        span.outcome = CUT_OFF


def model_called(model: str | None) -> None:
    if (span := _SPAN.get()) is not None:
        span.called(model)


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def model_used(given: Any, written: Any, cached: Any, cached_included: bool) -> None:
    if (span := _SPAN.get()) is None:
        return
    hit = _count(cached)
    span.used(_count(given) + (0 if cached_included else hit), hit, _count(written))
