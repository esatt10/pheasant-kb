from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime, time

SCHEMA_NAME = "pheasant_asof"
SETTING = "pheasant.as_of"

_INSTANT: ContextVar[str | None] = ContextVar("pheasant_as_of", default=None)
_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class InvalidInstant(ValueError): ...


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def now() -> str:
    return stamp(datetime.now(UTC))


def parse(value: str | None) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    current = datetime.now(UTC)
    try:
        if _DATE.match(text):
            day = date.fromisoformat(text)
            if day > current.date():
                raise InvalidInstant(f"as_of {text} is in the future")
            moment = min(datetime.combine(day, time(23, 59, 59), tzinfo=UTC), current)
        else:
            moment = datetime.fromisoformat(text)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            if moment > current:
                raise InvalidInstant(f"as_of {text} is in the future")
    except InvalidInstant:
        raise
    except (ValueError, OverflowError) as exc:
        raise InvalidInstant(
            f"as_of must be a date (2026-10-01) or an ISO 8601 time "
            f"(2026-10-01T15:00:00Z), not {text!r}"
        ) from exc
    return stamp(moment)


def bound() -> str | None:
    return _INSTANT.get()


@contextmanager
def bind(instant: str | None) -> Iterator[str | None]:
    if instant is not None and not _STAMP.match(instant):
        raise InvalidInstant(f"not a normalized instant: {instant!r}")
    token = _INSTANT.set(instant)
    try:
        yield instant
    finally:
        _INSTANT.reset(token)


@contextmanager
def latest() -> Iterator[None]:
    with bind(None):
        yield


def prelude_sql() -> str | None:
    instant = _INSTANT.get()
    if instant is None:
        return None
    return (
        f"SELECT 1 WHERE (set_config('search_path', '{SCHEMA_NAME}, public', true) || "
        f"set_config('{SETTING}', '{instant}', true)) IS NULL"
    )
