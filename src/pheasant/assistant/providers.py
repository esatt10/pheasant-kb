from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from pheasant import foundry
from pheasant.assistant.catalog import (
    AUTO_ORDER as CATALOG_AUTO_ORDER,
)
from pheasant.assistant.catalog import OPENAI_WIRE as OPENAI_WIRE
from pheasant.assistant.catalog import (
    PROVIDERS as CATALOG_PROVIDERS,
)
from pheasant.assistant.catalog import (
    ProviderSpec as CatalogProviderSpec,
)
from pheasant.assistant.catalog import (
    resolve_auto_provider as catalog_resolve_auto_provider,
)
from pheasant.config import model_abilities
from pheasant.media import shown
from pheasant.telemetry import spend_hold
from pheasant.telemetry.spans import instrument
from pheasant.telemetry.usage import METER

DEFAULT_TIMEOUT = 90.0
PROMPT_KEY_CHARS = 4000


class ProviderError(RuntimeError): ...


class OutputBudgetExhausted(ProviderError): ...


class OutputTruncated(ProviderError): ...


@dataclass
class TokenUsage:
    calls: int = 0
    retries: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    input_reports: int = 0
    output_reports: int = 0
    cached_input_tokens: int = 0
    cached_input_reports: int = 0
    reasoning_tokens: int = 0
    reasoning_reports: int = 0
    models: list[str] = field(default_factory=list)

    @property
    def model(self) -> str | None:
        return ", ".join(self.models) or None

    @property
    def reported_input(self) -> int | None:
        if not self.calls:
            return 0
        return self.input_tokens if self.input_reports == self.calls else None

    @property
    def reported_output(self) -> int | None:
        if not self.calls:
            return 0
        return self.output_tokens if self.output_reports == self.calls else None

    @property
    def reported_cached_input(self) -> int | None:
        if not self.calls:
            return 0
        return self.cached_input_tokens if self.cached_input_reports == self.calls else None

    @property
    def reported_reasoning(self) -> int | None:
        if not self.calls:
            return 0
        return self.reasoning_tokens if self.reasoning_reports == self.calls else None


_active_usage: ContextVar[TokenUsage | None] = ContextVar("pheasant_model_usage", default=None)


@contextmanager
def collect_token_usage() -> Iterator[TokenUsage]:
    usage = TokenUsage()
    token = _active_usage.set(usage)
    try:
        yield usage
    finally:
        _active_usage.reset(token)


def absorb_token_usage(spent: TokenUsage) -> None:
    usage = _active_usage.get()
    if usage is None or usage is spent:
        return
    for name in (
        "calls",
        "retries",
        "input_tokens",
        "output_tokens",
        "input_reports",
        "output_reports",
        "cached_input_tokens",
        "cached_input_reports",
        "reasoning_tokens",
        "reasoning_reports",
    ):
        setattr(usage, name, getattr(usage, name) + getattr(spent, name))
    usage.models.extend(model for model in spent.models if model not in usage.models)


_called_model: ContextVar[str | None] = ContextVar("pheasant_called_model", default=None)


def note_model_call(model: str | None = None) -> None:
    from pheasant import cancel_scope
    from pheasant.telemetry.spend import GUARD

    cancel_scope.check()
    GUARD.check()
    _called_model.set(model)
    usage = _active_usage.get()
    if usage is not None:
        usage.calls += 1
        _note_model(usage, model)


def note_model_used(model: str | None) -> None:
    usage = _active_usage.get()
    if usage is not None:
        _note_model(usage, model)


def _note_model(usage: TokenUsage, model: str | None) -> None:
    if model and model not in usage.models:
        usage.models.append(model)


def note_model_retry() -> None:
    usage = _active_usage.get()
    if usage is not None:
        usage.retries += 1


def _record_usage(
    input_tokens: object,
    output_tokens: object,
    *,
    cached_input_tokens: object = None,
    reasoning_tokens: object = None,
    kind: str = "chat",
    cached_included: bool = False,
) -> None:
    METER.model_call(
        kind,
        _called_model.get(),
        input_tokens,
        output_tokens,
        cached_input_tokens,
        reasoning_tokens,
        cached_included=cached_included,
    )
    usage = _active_usage.get()
    if usage is None:
        return
    if isinstance(input_tokens, int) and not isinstance(input_tokens, bool):
        usage.input_tokens += input_tokens
        usage.input_reports += 1
    if isinstance(output_tokens, int) and not isinstance(output_tokens, bool):
        usage.output_tokens += output_tokens
        usage.output_reports += 1
    if isinstance(cached_input_tokens, int) and not isinstance(cached_input_tokens, bool):
        usage.cached_input_tokens += cached_input_tokens
        usage.cached_input_reports += 1
    if isinstance(reasoning_tokens, int) and not isinstance(reasoning_tokens, bool):
        usage.reasoning_tokens += reasoning_tokens
        usage.reasoning_reports += 1


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    default_model: str
    default_base_url: str
    api_key_env: str
    key_hint: str


PROVIDERS: dict[str, ProviderSpec] = {
    "anthropic": ProviderSpec(
        id="anthropic",
        label="Anthropic",
        default_model="claude-sonnet-5-6",
        default_base_url="https://api.anthropic.com",
        api_key_env="ANTHROPIC_API_KEY",
        key_hint="sk-ant-…",
    ),
    "openai": ProviderSpec(
        id="openai",
        label="OpenAI",
        default_model="gpt-6-luna",
        default_base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        key_hint="sk-…",
    ),
    "gemini": ProviderSpec(
        id="gemini",
        label="Google Gemini",
        default_model="gemini-3.8-flash",
        default_base_url="https://generativelanguage.googleapis.com/v1beta",
        api_key_env="GEMINI_API_KEY",
        key_hint="AIza…",
    ),
}

AUTO_ORDER = ("anthropic", "openai", "gemini")


def resolve_auto_provider(env: dict[str, str] | None = None) -> str | None:
    return catalog_resolve_auto_provider(env)


ProviderSpec = CatalogProviderSpec
PROVIDERS = CATALOG_PROVIDERS
AUTO_ORDER = CATALOG_AUTO_ORDER


def paid_call(
    model: str | None, payload: dict, output_tokens: int, *, kind: str = "chat"
) -> AbstractContextManager[spend_hold.Hold]:
    note_model_call(model)
    return spend_hold.hold(
        kind,
        model,
        request_bytes=shown.billed_bytes(json.dumps(payload, ensure_ascii=False)),
        output_tokens=output_tokens,
    )


def _http_json(
    url: str,
    payload: dict,
    headers: dict[str, str],
    timeout: float,
) -> dict:
    for attempt in range(len(CONNECTION_RETRY_DELAYS) + 1):
        try:
            return _post_json(url, payload, headers, timeout)
        except _TransientConnection as exc:
            if attempt == len(CONNECTION_RETRY_DELAYS):
                raise ProviderError(str(exc)) from exc.__cause__
            note_model_retry()
            time.sleep(CONNECTION_RETRY_DELAYS[attempt])
            spend_hold.renew(exc)
    raise AssertionError("unreachable")  # pragma: no cover


CONNECTION_RETRY_DELAYS = (0.5, 2.0)


class _TransientConnection(Exception): ...


@instrument("http.model", attributes={"server.service": "model"}, require_parent=True)
def _post_json(url: str, payload: dict, headers: dict[str, str], timeout: float) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"content-type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:  # pragma: no cover - network path
        detail = exc.read().decode("utf-8", "replace")[:600]
        raise ProviderError(f"{exc.code} from provider: {detail}") from exc
    except urllib.error.URLError as exc:
        raise _TransientConnection(f"could not reach provider: {exc.reason}") from exc
    except TimeoutError as exc:
        raise ProviderError(f"provider did not answer within {timeout:g}s") from exc
    except OSError as exc:
        raise _TransientConnection(f"connection to provider failed: {exc}") from exc
    except ValueError as exc:
        raise ProviderError("provider returned a response that is not JSON") from exc


@instrument("http.model.stream", attributes={"server.service": "model"}, require_parent=True)
def _http_chat_stream(
    url: str,
    payload: dict,
    headers: dict[str, str],
    timeout: float,
    on_delta: Callable[[str], None],
) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"content-type": "application/json", "accept": "text/event-stream", **headers},
        method="POST",
    )
    pieces: list[str] = []
    usage: dict = {}
    finish_reason: str | None = None
    refusal: str | None = None
    done = False
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            for raw_line in response:
                line = raw_line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data_text = line[5:].strip()
                if data_text == "[DONE]":
                    done = True
                    break
                if not data_text:
                    continue
                chunk = json.loads(data_text)
                if not isinstance(chunk, dict):
                    raise ProviderError("provider returned a malformed stream event")
                if isinstance(chunk.get("usage"), dict):
                    usage = chunk["usage"]
                for choice in chunk.get("choices") or []:
                    if choice.get("index", 0) != 0:
                        continue
                    delta = choice.get("delta") or {}
                    content = delta.get("content")
                    if isinstance(content, str) and content:
                        pieces.append(content)
                        try:
                            on_delta(content)
                        except Exception:
                            pass
                    if delta.get("refusal"):
                        refusal = str(delta["refusal"])
                    if choice.get("finish_reason") is not None:
                        finish_reason = str(choice["finish_reason"])
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:600]
        raise ProviderError(f"{exc.code} from provider: {detail}") from exc
    except urllib.error.URLError as exc:
        raise ProviderError(f"could not reach provider: {exc.reason}") from exc
    except TimeoutError as exc:
        raise ProviderError(f"provider did not answer within {timeout:g}s") from exc
    except OSError as exc:
        raise ProviderError(f"connection to provider failed: {exc}") from exc
    except ValueError as exc:
        raise ProviderError("provider returned a malformed stream event") from exc
    if not done or finish_reason is None:
        raise ProviderError("provider stream ended before completion")
    return {
        "usage": usage,
        "choices": [
            {
                "message": {"content": "".join(pieces), "refusal": refusal},
                "finish_reason": finish_reason,
            }
        ],
    }


def complete(
    provider: str,
    *,
    api_key: str,
    system: str,
    prompt: str,
    model: str | None = None,
    base_url: str | None = None,
    max_output_tokens: int = 4096,
    timeout: float = DEFAULT_TIMEOUT,
    json_mode: bool = False,
    reasoning_effort: str | None = None,
    on_delta: Callable[[str], None] | None = None,
    pictures: list[tuple[int, str]] | None = None,
) -> str:
    spec = PROVIDERS.get(provider)
    if spec is None:
        raise ProviderError(
            f"unknown provider {provider!r}; expected one of {', '.join(sorted(PROVIDERS))}"
        )
    model = model or spec.default_model
    base = (base_url or spec.default_base_url).rstrip("/")
    if not api_key and not foundry.credential_headers(base, ""):
        raise ProviderError(f"no API key available for {spec.label}")
    if provider == "azure":
        if not base:
            raise ProviderError(
                "Azure AI Foundry needs its resource endpoint: set assistant.base_url to "
                "https://<resource>.services.ai.azure.com/openai/v1"
            )
        base = foundry.openai_v1_url(base)

    if provider == "anthropic":
        if reasoning_effort is not None:
            raise ProviderError("reasoning_effort is only supported by OpenAI-wire providers")
        shown_prompt = shown.anthropic_content(prompt, pictures or [])
        return _anthropic(base, api_key, model, system, shown_prompt, max_output_tokens, timeout)
    if provider in OPENAI_WIRE:
        return _openai(
            base,
            api_key,
            model,
            system,
            shown.openai_content(prompt, pictures or []),
            max_output_tokens,
            timeout,
            json_mode=json_mode,
            reasoning_effort=reasoning_effort,
            on_delta=on_delta,
            label=spec.label,
        )
    if reasoning_effort is not None:
        raise ProviderError("reasoning_effort is only supported by OpenAI-wire providers")
    return _gemini(
        base, api_key, model, system, prompt, max_output_tokens, timeout, json_mode=json_mode
    )


def _anthropic(
    base: str, key: str, model: str, system: str, prompt: Any, max_tokens: int, timeout: float
) -> str:
    payload = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": prompt}],
    }
    headers = {"anthropic-version": "2023-06-01"}
    if foundry.is_foundry_url(base):
        headers.update(foundry.credential_headers(base, key))
    if key:
        headers["x-api-key"] = key
    with paid_call(model, payload, max_tokens):
        data = _http_json(f"{base}/v1/messages", payload, headers, timeout)
        reported = data.get("usage") or {}
        _record_usage(
            reported.get("input_tokens"),
            reported.get("output_tokens"),
            cached_input_tokens=reported.get("cache_read_input_tokens"),
        )
    if data.get("stop_reason") == "refusal":
        raise ProviderError("the model declined to answer this question")
    parts = [
        block.get("text", "")
        for block in data.get("content", [])
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    text = "".join(parts).strip()
    if data.get("stop_reason") == "max_tokens" and text:
        raise OutputTruncated(f"Anthropic model {model} stopped at its {max_tokens}-token limit")
    if not text:
        if data.get("stop_reason") == "max_tokens":
            raise OutputBudgetExhausted(
                f"Anthropic stopped at its {max_tokens}-token output cap before writing any text"
            )
        raise ProviderError("empty response from Anthropic")
    return text


def _record_openai_usage(data: dict) -> None:
    reported = data.get("usage") or {}
    prompt_details = reported.get("prompt_tokens_details") or {}
    completion_details = reported.get("completion_tokens_details") or {}
    _record_usage(
        reported.get("prompt_tokens"),
        reported.get("completion_tokens"),
        cached_input_tokens=prompt_details.get("cached_tokens"),
        reasoning_tokens=completion_details.get("reasoning_tokens"),
        cached_included=True,
    )


def _caches_by_key(base: str) -> bool:
    return urllib.parse.urlsplit(base).hostname == "api.openai.com" or foundry.is_foundry_url(base)


def _prompt_key(model: str, system: str, prompt: Any) -> str:
    opening = prompt if isinstance(prompt, str) else json.dumps(prompt, ensure_ascii=False)
    said = f"{model}\n{system}\n{opening[:PROMPT_KEY_CHARS]}"
    return "pheasant-" + hashlib.sha256(said.encode("utf-8")).hexdigest()[:32]


def _openai(
    base: str,
    key: str,
    model: str,
    system: str,
    prompt: str,
    max_tokens: int,
    timeout: float,
    *,
    json_mode: bool = False,
    reasoning_effort: str | None = None,
    on_delta: Callable[[str], None] | None = None,
    label: str = "OpenAI",
) -> str:
    token_field = "max_completion_tokens" if model.startswith("gpt-6") else "max_tokens"
    payload: dict = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        token_field: max_tokens,
    }
    if reasoning_effort is not None:
        efforts = model_abilities.chat(model).reasoning_efforts
        if not efforts:
            raise ProviderError(f"reasoning_effort is not enabled for {label} model {model!r}")
        if reasoning_effort not in efforts:
            raise ProviderError(f"unsupported reasoning_effort {reasoning_effort!r}")
        payload["reasoning_effort"] = reasoning_effort
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    if hosted := _caches_by_key(base):
        payload["prompt_cache_key"] = _prompt_key(model, system, prompt)
    if on_delta is not None:
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
    headers = foundry.credential_headers(base, key)
    url = f"{base}/chat/completions"
    while True:
        try:
            with paid_call(model, payload, max_tokens):
                data = (
                    _http_chat_stream(url, payload, headers, timeout, on_delta)
                    if on_delta is not None
                    else _http_json(url, payload, headers, timeout)
                )
                _record_openai_usage(data)
            break
        except ProviderError as exc:
            reason = str(exc)
            if "max_tokens" in payload and "max_tokens" in reason:
                note_model_retry()
                payload["max_completion_tokens"] = payload.pop("max_tokens")
            elif "response_format" in payload and "response_format" in reason:
                note_model_retry()
                payload.pop("response_format")
            elif "stream_options" in payload and "stream_options" in reason:
                note_model_retry()
                payload.pop("stream_options")
            elif hosted and "prompt_cache_key" in payload and "prompt_cache_key" in reason:
                note_model_retry()
                payload.pop("prompt_cache_key")
            else:
                raise
    choices = data.get("choices") or []
    choice = choices[0] if choices else {}
    message = choice.get("message") or {}
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    text = (content or "").strip()
    if choice.get("finish_reason") == "length":
        if not text:
            raise OutputBudgetExhausted(
                f"{label} model {model} spent its {max_tokens}-token output budget "
                "(reasoning included) before writing any text"
            )
        raise OutputTruncated(
            f"{label} model {model} stopped at its {max_tokens}-token output limit"
        )
    if not text:
        if message.get("refusal"):
            raise ProviderError("the model declined to answer this question")
        raise ProviderError(f"empty response from {label}")
    return text


def _record_gemini_usage(data: dict) -> None:
    reported = data.get("usageMetadata") or {}
    _record_usage(
        reported.get("promptTokenCount"),
        reported.get("candidatesTokenCount"),
        cached_input_tokens=reported.get("cachedContentTokenCount"),
        reasoning_tokens=reported.get("thoughtsTokenCount"),
    )


def _gemini(
    base: str,
    key: str,
    model: str,
    system: str,
    prompt: str,
    max_tokens: int,
    timeout: float,
    *,
    json_mode: bool = False,
) -> str:
    generation: dict = {"maxOutputTokens": max_tokens}
    if json_mode:
        generation["responseMimeType"] = "application/json"
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": generation,
    }
    headers = {"x-goog-api-key": key}
    url = f"{base}/models/{model}:generateContent"
    try:
        with paid_call(model, payload, max_tokens):
            data = _http_json(url, payload, headers, timeout)
            _record_gemini_usage(data)
    except ProviderError as exc:
        if "responseMimeType" not in generation or "responseMimeType" not in str(exc):
            raise
        note_model_retry()
        generation.pop("responseMimeType")
        with paid_call(model, payload, max_tokens):
            data = _http_json(url, payload, headers, timeout)
            _record_gemini_usage(data)
    candidates = data.get("candidates") or []
    parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
    text = "".join(part.get("text", "") for part in parts if not part.get("thought")).strip()
    if candidates and candidates[0].get("finishReason") == "MAX_TOKENS" and text:
        raise OutputTruncated(f"Gemini model {model} stopped at its {max_tokens}-token limit")
    if not text:
        if candidates and candidates[0].get("finishReason") == "MAX_TOKENS":
            raise OutputBudgetExhausted(
                f"Gemini model {model} spent its {max_tokens}-token output budget "
                "(thinking included) before writing any text"
            )
        raise ProviderError("empty response from Gemini")
    return text
