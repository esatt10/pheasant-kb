from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from pheasant.services.errors import InvalidRequest

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")
_SESSION: ContextVar[str | None] = ContextVar("pheasant_agent_session", default=None)


def current() -> str | None:
    return _SESSION.get()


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
