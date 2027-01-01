from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

Check = Callable[[], dict[str, Any]]


@dataclass
class After:
    on_passages: Callable[[dict[str, Any]], None] | None = None
    late: bool = True
    checks: list[tuple[str, Check]] = field(default_factory=list)
    running: Any = None

    def add(self, name: str, check: Check) -> None:
        self.checks.append((name, check))


_AFTER: ContextVar[After | None] = ContextVar("pheasant_after_answer", default=None)


@contextmanager
def bound(after: After | None) -> Iterator[After | None]:
    held = _AFTER.set(after)
    try:
        yield after
    finally:
        _AFTER.reset(held)


def current() -> After | None:
    return _AFTER.get()


def waiting() -> After | None:
    after = _AFTER.get()
    return after if after is not None and after.late else None
