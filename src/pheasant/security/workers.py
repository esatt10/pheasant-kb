from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

NEVER = frozenset({"security.manage", "infrastructure.manage", "keys.self"})


@dataclass(frozen=True)
class BuiltInWorker:
    name: str
    does: str
    permissions: frozenset[str]


@dataclass
class _Door:
    names_required: bool = False


DOOR = _Door()
_KNOWN: dict[str, BuiltInWorker] = {}
_ACTING: ContextVar[BuiltInWorker | None] = ContextVar("pheasant_built_in_worker", default=None)
_BY_HAND: ContextVar[bool] = ContextVar("pheasant_by_hand", default=False)


def declare(name: str, does: str, permissions: Iterable[str]) -> BuiltInWorker:
    worker = BuiltInWorker(name, does, frozenset(permissions))
    if worker.permissions & NEVER:
        raise ValueError(f"a built-in worker cannot hold {sorted(worker.permissions & NEVER)}")
    held = _KNOWN.setdefault(name, worker)
    if held != worker:
        raise ValueError(f"the built-in worker {name!r} is already declared with other rights")
    return held


def known() -> tuple[BuiltInWorker, ...]:
    return tuple(_KNOWN[name] for name in sorted(_KNOWN))


def acting() -> BuiltInWorker | None:
    return _ACTING.get()


def thread(name: str, target: Callable[..., Any], title: str) -> Any:
    from threading import Thread

    return Thread(target=running_as(name, target), name=title, daemon=True)


def require_names(required: bool) -> None:
    DOOR.names_required = bool(required)


def by_hand(on: bool) -> None:
    _BY_HAND.set(on)


def is_by_hand() -> bool:
    return _BY_HAND.get()


def _open() -> bool:
    return _BY_HAND.get() or not DOOR.names_required


def may(permission: str) -> bool:
    worker = _ACTING.get()
    if worker is not None:
        return permission in worker.permissions
    return _open()


def unattended() -> bool:
    return _ACTING.get() is not None or _open()


@contextmanager
def act_as(name: str) -> Iterator[BuiltInWorker]:
    worker = _KNOWN[name]
    token = _ACTING.set(worker)
    try:
        yield worker
    finally:
        _ACTING.reset(token)


def running_as(name: str, target: Callable[..., Any]) -> Callable[..., Any]:
    if name not in _KNOWN:
        raise ValueError(f"no built-in worker is called {name!r}")

    def run(*args: Any, **kwargs: Any) -> Any:
        with act_as(name):
            return target(*args, **kwargs)

    return run


_CONTENT = ("knowledge.use", "sources.manage", "artifacts.manage", "jobs.manage")
SYNCS = declare("syncs", "Reads sources and keeps the index current", _CONTENT).name
UPKEEP = declare("upkeep", "Tidies, holds and repairs", (*_CONTENT, "settings.manage")).name
WATCHES = declare("watches", "Checks watched questions after a sync", _CONTENT).name
WEB_PAGES = declare("web-pages", "Keeps the public pages an answer cited", _CONTENT).name
AGENT_JOBS = declare("agent-jobs", "Hands work to a person's own agent", ()).name
WARM = declare("warm", "Reads search tables into memory", ("knowledge.use",)).name
