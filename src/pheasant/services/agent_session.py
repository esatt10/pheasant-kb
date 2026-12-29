from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from pheasant.services.errors import InvalidRequest

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")
_SESSION: ContextVar[str | None] = ContextVar("pheasant_agent_session", default=None)
_DOING: ContextVar[dict[str, Any] | None] = ContextVar("pheasant_agent_doing", default=None)


def current() -> str | None:
    return _SESSION.get()


def provenance() -> dict[str, str]:
    from pheasant.telemetry import run_scope

    run, doing = run_scope.current(), _DOING.get() or {}
    told = {"agent_session": _SESSION.get(), **doing}
    if run is not None:
        told["agent_run"] = run.job_id
    return {name: str(value) for name, value in told.items() if value}


@contextmanager
def doing(step: str, approval: str | None, run: str | None = None) -> Iterator[None]:
    held = {**(_DOING.get() or {}), "agent": "pheasant", "agent_step": step}
    held |= {"agent_approval": approval} | ({"agent_run": run} if run else {})
    token = _DOING.set(held)
    try:
        yield
    finally:
        _DOING.reset(token)


@contextmanager
def within(run: str) -> Iterator[None]:
    token = _DOING.set({"agent_run": run})
    try:
        yield
    finally:
        _DOING.reset(token)


@contextmanager
def bound(session: str | None) -> Iterator[None]:
    named = (session or "").strip() or None
    if named is not None and not _ID.match(named):
        raise InvalidRequest("a session id has at most 120 letters, digits, '.', ':', '_' or '-'")
    token = _SESSION.set(named)
    try:
        yield
    finally:
        _SESSION.reset(token)
