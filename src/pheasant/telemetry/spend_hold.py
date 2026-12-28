from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.error import URLError

from pheasant.persistence import spend_book
from pheasant.telemetry import run_scope, spend

logger = logging.getLogger(__name__)


class Hold:
    def __init__(self, max_micros: int, take: Callable[[], tuple[Any, str] | None]) -> None:
        self.max_micros = max_micros
        self.paid_micros: int | None = None
        self._take = take
        self._taken = take()

    def renew(self, failure: BaseException) -> None:
        self.close(failure)
        self._taken = self._take()

    def close(self, failure: BaseException | None) -> None:
        taken, self._taken = self._taken, None
        if taken is not None:
            _close(taken, self, failure)

    def paid(self, micros: int | None) -> None:
        self.paid_micros = (self.paid_micros or 0) + (
            self.max_micros if micros is None else int(micros)
        )


_HOLD: ContextVar[Hold | None] = ContextVar("pheasant_spend_hold", default=None)


def current() -> Hold | None:
    return _HOLD.get()


def renew(failure: BaseException) -> None:
    held = _HOLD.get()
    if held is not None:
        held.renew(failure)


def never_billed(error: BaseException | None) -> bool:
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, URLError) or getattr(error, "not_billed", False):
            return True
        seen.add(id(error))
        error = error.__cause__
    return False


def _stop(scope: run_scope.RunScope, reason: str, message: str) -> run_scope.WorkStopped:
    return scope.stop(reason, message)


def _most(model: str | None, request_bytes: int, output_tokens: int) -> int | None:
    price = spend.GUARD.price_of(model)
    if price is None or price[0] is None or (output_tokens and price[1] is None):
        return None
    dearest = (max(price[0], price[2] or 0.0), price[1], None)
    return spend.micros(dearest, request_bytes, output_tokens, 0)


def _take(
    kind: str, model: str | None, most: int | None, scope: run_scope.RunScope | None
) -> tuple[Any, str] | None:
    config, state = spend.GUARD.target()
    if state is None:
        if scope is not None:
            raise _stop(scope, "unmetered", "no spending record is connected; nothing was called")
        return None
    if scope is not None:
        scope.check()
        if not config.observability.usage:
            raise _stop(
                scope,
                "unmetered",
                "usage metering is off (observability.usage), so work that runs by itself "
                "calls no model",
            )
        if most is None:
            raise _stop(
                scope,
                "unpriced",
                f"{model or 'this model'} has no stated price, so work that runs by itself "
                "does not call it",
            )
        scope.counted()
    if most is None or (most == 0 and scope is None):
        return None
    month = spend.GUARD.month_bucket()
    buckets = [*([month] if month is not None else []), *(scope.buckets if scope else ())]
    if not buckets:
        return None
    try:
        taken = spend_book.take(
            state,
            buckets,
            most,
            kind=kind,
            model=str(model or ""),
            job_id=scope.job_id if scope else "",
            verify=scope.verify if scope else None,
        )
    except spend_book.NoRoom as exc:
        if scope is None:
            raise spend.GUARD.refusal(exc.used_micros) from None
        raise _stop(
            scope, "budget", f"stopped before a call: {exc.bucket.kind} has no room left"
        ) from None
    except run_scope.WorkStopped as exc:
        if scope is None:
            raise
        raise _stop(scope, exc.reason, str(exc)) from None
    return state, taken


@contextmanager
def hold(
    kind: str,
    model: str | None,
    *,
    request_bytes: int = 0,
    output_tokens: int = 0,
    max_micros: int | None = None,
) -> Iterator[Hold]:
    scope = run_scope.current()
    most = _most(model, request_bytes, output_tokens) if max_micros is None else int(max_micros)
    held = Hold(most or 0, lambda: _take(kind, model, most, scope))
    token = _HOLD.set(held)
    failure: BaseException | None = None
    try:
        yield held
    except BaseException as exc:
        failure = exc
        raise
    finally:
        _HOLD.reset(token)
        held.close(failure)


def _close(taken: tuple[Any, str], held: Hold, failure: BaseException | None) -> None:
    state, reservation = taken
    if held.paid_micros is not None:
        amount, outcome = held.paid_micros, spend_book.SETTLED
    elif never_billed(failure):
        amount, outcome = 0, spend_book.RELEASED
    else:
        amount, outcome = held.max_micros, spend_book.LOST
    try:
        spend_book.close(state, reservation, amount, outcome)
    except Exception:  # noqa: BLE001 - an open reservation keeps counting as spent
        logger.warning(
            "a model call's cost could not be settled; its most stays counted", exc_info=True
        )
