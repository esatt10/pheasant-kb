from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from pheasant.assistant.catalog import OPENAI_WIRE
from pheasant.assistant.providers import (
    PROVIDERS,
    OutputBudgetExhausted,
    OutputTruncated,
    ProviderError,
    complete,
    note_model_retry,
)
from pheasant.config import model_abilities
from pheasant.media import shown
from pheasant.request_budget import DeadlineExceeded

REASONING_HEADROOM = 8192

_UNAVAILABLE: dict[tuple[str, str, str, str], float] = {}
_AVAILABILITY_LOCK = threading.Lock()
_EFFORT_ORDER = {"none": 0, "low": 1, None: 2}


def at_effort(llm: Any, effort: str | None) -> tuple[Any, str | None]:
    if (
        llm is None
        or effort is None
        or getattr(llm, "provider", None) not in OPENAI_WIRE
        or effort not in model_abilities.chat(getattr(llm, "model_id", None)).reasoning_efforts
        or not callable(getattr(llm, "with_reasoning_effort", None))
    ):
        return llm, None
    configured = getattr(llm, "reasoning_effort", None)
    lowest = min((effort, configured), key=lambda e: _EFFORT_ORDER.get(e, 2))
    if lowest == configured:
        return llm, None
    return llm.with_reasoning_effort(lowest), lowest


def reset_availability() -> None:
    with _AVAILABILITY_LOCK:
        _UNAVAILABLE.clear()


def _availability_key(llm: Any) -> tuple[str, str, str, str]:
    return (
        llm.provider,
        llm.base_url or "",
        llm.model_id,
        hashlib.sha256(llm.api_key.encode()).hexdigest(),
    )


_THINKING: set[tuple[str, str, str]] = set()
_THINKING_LOCK = threading.Lock()


def forget_thinking_models() -> None:
    with _THINKING_LOCK:
        _THINKING.clear()


@dataclass
class LLM:
    provider: str
    api_key: str
    model: str | None = None
    base_url: str | None = None
    source: str = "environment"
    max_output_tokens: int = 4096
    timeout: float = 90.0
    reasoning_effort: str | None = None
    deadline_monotonic: float | None = None
    last_failure: str | None = field(default=None, compare=False, repr=False)
    region: Any = field(default=None, compare=False, repr=False)

    @property
    def model_id(self) -> str:
        spec = PROVIDERS.get(self.provider)
        return self.model or (spec.default_model if spec else "unknown")

    def available(self) -> bool:
        with _AVAILABILITY_LOCK:
            key = _availability_key(self)
            if _UNAVAILABLE.get(key, 0) > time.monotonic():
                return False
            _UNAVAILABLE.pop(key, None)
            return True

    def with_model(self, model: str) -> LLM:
        return replace(self, model=model)

    def with_reasoning_effort(self, effort: str | None) -> LLM:
        return replace(self, reasoning_effort=effort)

    def with_deadline(self, deadline: float | None) -> LLM:
        return replace(self, deadline_monotonic=deadline)

    def complete(
        self,
        system: str,
        prompt: str,
        *,
        max_output_tokens: int | None = None,
        json_mode: bool = False,
        on_delta: Callable[[str], None] | None = None,
    ) -> str:
        cap = max_output_tokens or self.max_output_tokens
        key = (self.provider, self.base_url or "", self.model_id)
        with _THINKING_LOCK:
            thinks = key in _THINKING
        try:
            return self._call(
                system, prompt, cap + (REASONING_HEADROOM if thinks else 0), json_mode, on_delta
            )
        except (OutputBudgetExhausted, OutputTruncated):
            if thinks:
                raise
            note_model_retry()
            with _THINKING_LOCK:
                _THINKING.add(key)
            restart = getattr(on_delta, "restart", None)
            if callable(restart):
                restart()
            return self._call(system, prompt, cap + REASONING_HEADROOM, json_mode, on_delta)

    def _call(
        self,
        system: str,
        prompt: str,
        cap: int,
        json_mode: bool,
        on_delta: Callable[[str], None] | None,
    ) -> str:
        timeout = self.timeout
        if self.deadline_monotonic is not None:
            remaining = self.deadline_monotonic - time.monotonic()
            if remaining <= 0:
                raise DeadlineExceeded("assistant request deadline exceeded")
            timeout = min(timeout, remaining)
        kwargs: dict[str, Any] = {"json_mode": True} if json_mode else {}
        if on_delta is not None:
            kwargs["on_delta"] = on_delta
        sees = model_abilities.sees(self.model_id)
        if sees and (held := shown.pictures(self.region, prompt)):
            kwargs["pictures"] = held
        started = time.perf_counter()
        try:
            try:
                response = complete(
                    self.provider,
                    api_key=self.api_key,
                    system=system,
                    prompt=prompt,
                    model=self.model,
                    base_url=self.base_url,
                    max_output_tokens=cap,
                    timeout=timeout,
                    reasoning_effort=self.reasoning_effort,
                    **kwargs,
                )
            finally:
                from pheasant.request_budget import record_active_timing

                record_active_timing(
                    "provider_request",
                    time.perf_counter() - started,
                    provider=self.provider,
                    model=self.model_id,
                    reasoning_effort=self.reasoning_effort,
                )
        except ProviderError as exc:
            message = str(exc)
            if message.startswith(("401 ", "403 ", "404 ", "429 ", "5")) or any(
                text in message for text in ("could not reach", "connection to", "did not answer")
            ):
                with _AVAILABILITY_LOCK:
                    _UNAVAILABLE[_availability_key(self)] = time.monotonic() + 60
            if self.deadline_monotonic is not None and time.monotonic() >= self.deadline_monotonic:
                raise DeadlineExceeded("assistant request deadline exceeded") from None
            raise
        with _AVAILABILITY_LOCK:
            _UNAVAILABLE.pop(_availability_key(self), None)
        if self.deadline_monotonic is not None and time.monotonic() >= self.deadline_monotonic:
            raise DeadlineExceeded("assistant request deadline exceeded")
        return response

    def try_complete(self, system: str, prompt: str, **kwargs: Any) -> str | None:
        self.last_failure = None
        try:
            return self.complete(system, prompt, **kwargs)
        except ProviderError as exc:
            self.last_failure = str(exc) or type(exc).__name__
            return None


def llm_from_selection(selection: dict | None, settings: Any) -> LLM | None:
    if not selection:
        return None
    return LLM(
        provider=selection["provider"],
        api_key=selection["api_key"],
        model=selection.get("model"),
        base_url=selection.get("base_url"),
        source=selection.get("source", "environment"),
        max_output_tokens=int(getattr(settings, "max_output_tokens", 4096) or 4096),
        timeout=float(getattr(settings, "request_timeout_seconds", 90.0) or 90.0),
        reasoning_effort=getattr(settings, "reasoning_effort", None),
    )
