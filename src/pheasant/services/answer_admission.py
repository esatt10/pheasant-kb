from __future__ import annotations

import asyncio
import threading
import time
from typing import TYPE_CHECKING, Any

from pheasant.persistence import answer_slots
from pheasant.persistence.answer_slots import Slot
from pheasant.services import ServiceContext
from pheasant.services.errors import AssistantBusy, DeepResearchBusy

if TYPE_CHECKING:
    from pheasant.services.assistant import AnswerRequest

_ADMISSION_LOCK = threading.Lock()
_SLOT_FREED = threading.Condition(_ADMISSION_LOCK)
_ACTIVE = 0
_POLL_SECONDS = 0.25
MAX_ANSWER_CONCURRENCY = 256


class AnswerPermit:
    def __init__(self, counted: bool = False, *, deep: Slot | None = None) -> None:
        self._counted = bool(counted)
        self._released = False
        self._lock = threading.Lock()
        self._slot = deep

    @property
    def deep(self) -> bool:
        return self._slot is not None

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        if self._slot is not None:
            self._slot.release()
        global _ACTIVE
        with _SLOT_FREED:
            if self._counted:
                _ACTIVE = max(0, _ACTIVE - 1)
            _SLOT_FREED.notify_all()


def is_deep(request: AnswerRequest, config: Any = None) -> bool:
    from pheasant.assistant.routing import pinned_deep

    if request.intent and str(request.intent).strip().lower() == "compose":
        return False
    settings = getattr(config, "assistant", None)
    return pinned_deep(
        request.question,
        request.depth or (request.options or {}).get("depth"),
        keywords_on=getattr(settings, "keywords", True) is not False,
    )


def _deep_slot(context: ServiceContext) -> Slot | None:
    from pheasant.telemetry import answer_spend
    from pheasant.telemetry.spend import GUARD

    limit = answer_spend.effective_concurrency(context.config, GUARD.controls())
    return answer_slots.take(context.state, "deep", limit)


def _latency(context: ServiceContext) -> Any:
    return getattr(getattr(context.config, "assistant", None), "latency", None)


def configured_answer_limit(config: Any) -> int:
    latency = getattr(getattr(config, "assistant", None), "latency", None)
    return max(0, int(getattr(latency, "max_concurrent_answers", 0) or 0))


def effective_answer_limit(config: Any, saved: dict[str, Any]) -> int:
    if saved.get("max_concurrent_answers") is not None:
        return int(saved["max_concurrent_answers"])
    return configured_answer_limit(config)


def _answer_limit(context: ServiceContext) -> int:
    from pheasant.telemetry.spend import GUARD

    return effective_answer_limit(context.config, GUARD.controls())


def _wait_seconds(context: ServiceContext) -> float:
    return max(0.0, float(getattr(_latency(context), "admission_wait_seconds", 0) or 0))


def acquire(
    context: ServiceContext, request: AnswerRequest | None = None, *, wait: float | None = None
) -> AnswerPermit:
    global _ACTIVE
    deep = None
    if request is not None and is_deep(request, context.config):
        deep = _deep_slot(context)
        if deep is None:
            raise DeepResearchBusy()
    limit = _answer_limit(context)
    if limit <= 0:
        return AnswerPermit(deep=deep)
    deadline = time.monotonic() + (_wait_seconds(context) if wait is None else max(0.0, wait))
    with _SLOT_FREED:
        while _ACTIVE >= limit:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            _SLOT_FREED.wait(remaining)
        else:
            _ACTIVE += 1
            return AnswerPermit(True, deep=deep)
    if deep is not None:
        deep.release()
    raise AssistantBusy()


async def acquire_waiting(
    context: ServiceContext, request: AnswerRequest | None = None
) -> AnswerPermit:
    deadline = time.monotonic() + _wait_seconds(context)
    while True:
        try:
            return acquire(context, request, wait=0)
        except AssistantBusy:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            await asyncio.sleep(min(_POLL_SECONDS, remaining))


def deep_spend(context: ServiceContext, request: AnswerRequest) -> Any:
    if not is_deep(request, context.config):
        return None
    from pheasant.telemetry import answer_spend
    from pheasant.telemetry.spend import GUARD

    config = context.config
    currency = getattr(getattr(config, "models", None), "currency", "USD") or "USD"
    return answer_spend.AnswerSpend(
        answer_spend.effective_limit(config, GUARD.controls()),
        enforced=bool(getattr(config.observability, "usage", False) and GUARD.bound),
        currency=currency,
    )
