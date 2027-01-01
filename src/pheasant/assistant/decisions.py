from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any

import pheasant.assistant.providers as _providers
import pheasant.assistant.systemone as _systemone
from pheasant import foundry
from pheasant.assistant.catalog import OPENAI_WIRE
from pheasant.assistant.providers import ProviderError
from pheasant.config.assistant_decisions import DEFAULT_REPAIR_EFFORTS
from pheasant.request_budget import DeadlineExceeded

DEFAULT_MODEL = "gpt-6-luna"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_API_KEY_ENV = "OPENAI_API_KEY"

MODES = ("beta", "shadow", "off")

GATES = ("sufficiency", "followup", "prune", "accept")
DEFAULT_GATES = ("sufficiency", "followup", "accept")
JUDGE_RESERVED_TOKENS = 2_048
CHARS_PER_TOKEN = 3

_PERMANENT = ("401 ", "403 ", "404 ")

_UNAVAILABLE: dict[tuple[str, str], str] = {}
_UNAVAILABLE_LOCK = threading.Lock()


class DecisionUnavailable(ProviderError): ...


def reset_circuit() -> None:
    with _UNAVAILABLE_LOCK:
        _UNAVAILABLE.clear()


@dataclass(frozen=True)
class Predicate:
    name: str
    probability: float


@dataclass(frozen=True)
class Choice:
    name: str
    choice: str
    probabilities: dict[str, float]
    confidence: float | None


@dataclass(frozen=True)
class Score:
    name: str
    score: float
    probabilities: dict[str, float]
    confidence: float | None


@dataclass(frozen=True)
class Refusal:
    name: str


@dataclass
class DecisionResult:
    answers: dict[str, Predicate | Choice | Score | Refusal]
    seconds: float
    input_tokens: int | None = None

    def probability(self, name: str) -> float | None:
        answer = self.answers.get(name)
        return answer.probability if isinstance(answer, Predicate) else None

    def choice(self, name: str) -> Choice | None:
        answer = self.answers.get(name)
        return answer if isinstance(answer, Choice) else None

    def score(self, name: str) -> Score | None:
        answer = self.answers.get(name)
        return answer if isinstance(answer, Score) else None

    def refused(self, name: str) -> bool:
        return isinstance(self.answers.get(name), Refusal)


def predicate(name: str, instructions: str) -> dict[str, Any]:
    return {"type": "predicate", "name": name, "instructions": instructions}


def choice(name: str, instructions: str, options: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "type": "choice",
        "name": name,
        "instructions": instructions,
        "choices": [{"value": value, "description": text} for value, text in options],
    }


def score(name: str, instructions: str, levels: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "type": "score",
        "name": name,
        "instructions": instructions,
        "levels": [{"label": label, "description": text} for label, text in levels],
    }


def _validate(questions: list[dict[str, Any]]) -> None:
    if not questions:
        raise DecisionUnavailable("no questions to ask")
    names = [str(question.get("name") or "") for question in questions]
    if any(not name for name in names) or len(set(names)) != len(names):
        raise DecisionUnavailable("question names must be present and unique")
    for question in questions:
        if question.get("type") == "choice" and len(question.get("choices") or []) < 2:
            raise DecisionUnavailable(f"choice {question['name']!r} needs at least two options")
        if question.get("type") == "score" and len(question.get("levels") or []) < 2:
            raise DecisionUnavailable(f"score {question['name']!r} needs at least two levels")


def _parse(data: Any) -> dict[str, Predicate | Choice | Score | Refusal]:
    if not isinstance(data, dict) or not isinstance(data.get("answers"), list):
        raise DecisionUnavailable("decisions endpoint returned no answers array")
    parsed: dict[str, Predicate | Choice | Score | Refusal] = {}
    for raw in data["answers"]:
        if not isinstance(raw, dict) or not raw.get("name"):
            continue
        name, kind = str(raw["name"]), raw.get("type")
        try:
            if kind == "predicate":
                parsed[name] = Predicate(name, float(raw["probability"]))
            elif kind == "choice":
                parsed[name] = Choice(
                    name,
                    str(raw["choice"]),
                    {
                        str(item.get("value")): float(item.get("probability") or 0.0)
                        for item in raw.get("probabilities") or []
                        if isinstance(item, dict)
                    },
                    _float_or_none(raw.get("confidence")),
                )
            elif kind == "score":
                parsed[name] = Score(
                    name,
                    float(raw["score"]),
                    {
                        str(item.get("label") or item.get("value")): float(
                            item.get("probability") or 0.0
                        )
                        for item in raw.get("probabilities") or []
                        if isinstance(item, dict)
                    },
                    _float_or_none(raw.get("confidence")),
                )
            else:
                parsed[name] = Refusal(name)
        except (KeyError, TypeError, ValueError):
            parsed[name] = Refusal(name)
    return parsed


def _float_or_none(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


@dataclass
class Decider:
    api_key: str
    model: str = DEFAULT_MODEL
    base_url: str | None = None
    api: str = "decisions"
    timeout: float = 10.0
    mode: str = "beta"
    gates: tuple[str, ...] = DEFAULT_GATES
    sufficient_threshold: float = 0.25
    relevant_threshold: float = 0.2
    accept_threshold: float = 0.55
    citation_threshold: float | None = None
    prune_min_keep: int = 3
    draft_reasoning_effort: str | None = "low"
    max_repairs: int = 1
    repair_efforts: tuple[str, ...] = DEFAULT_REPAIR_EFFORTS
    drafts: int = 1
    draft_passages: str = "shared"
    brief_drafts: bool = False
    source: str = "environment"
    context_tokens: int = 32_768
    deadline_monotonic: float | None = None
    last_failure: str | None = field(default=None, compare=False, repr=False)

    @property
    def base(self) -> str:
        return (self.base_url or DEFAULT_BASE_URL).rstrip("/")

    @property
    def endpoint(self) -> str:
        if self.api == "systemone":
            return foundry.systemone_url(self.base)
        return f"{foundry.openai_v1_url(self.base)}/decisions"

    @property
    def unavailable_reason(self) -> str | None:
        with _UNAVAILABLE_LOCK:
            return _UNAVAILABLE.get((self.endpoint, self.model))

    def fit(self, fixed: str, passages: list[str]) -> list[str] | None:
        room = (self.context_tokens - JUDGE_RESERVED_TOKENS) * CHARS_PER_TOKEN - len(fixed)
        if room <= 0:
            return None
        if sum(len(text) for text in passages) <= room:
            return list(passages)
        caps = {index: len(text) for index, text in enumerate(passages)}
        remaining, open_ = room, dict(caps)
        while open_:
            share = remaining // len(open_)
            small = {index: size for index, size in open_.items() if size <= share}
            if not small:
                for index in open_:
                    caps[index] = share
                break
            for index, size in small.items():
                remaining -= size
                del open_[index]
        return [text[: caps[index]] for index, text in enumerate(passages)]

    def with_deadline(self, deadline: float | None) -> Decider:
        return replace(self, deadline_monotonic=deadline)

    def with_mode(self, mode: str) -> Decider:
        return replace(self, mode=mode)

    def with_gates(self, gates: tuple[str, ...]) -> Decider:
        return replace(self, gates=gates)

    def with_repairs(self, max_repairs: int, efforts: tuple[str, ...]) -> Decider:
        return replace(self, max_repairs=max_repairs, repair_efforts=efforts)

    def repair_effort(self, attempt: int) -> str:
        efforts = self.repair_efforts
        return efforts[attempt - 1] if 0 < attempt <= len(efforts) else "full"

    def gate(self, name: str, mode: str = "beta") -> bool:
        return self.mode == mode and name in self.gates

    def describe(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "api": self.api,
            "model": self.model,
            "gates": list(self.gates),
            "credential_source": self.source,
            "thresholds": {
                "sufficient": self.sufficient_threshold,
                "relevant": self.relevant_threshold,
                "accept": self.accept_threshold,
                **(
                    {"citation": self.citation_threshold}
                    if self.citation_threshold is not None
                    else {}
                ),
            },
            "draft_reasoning_effort": self.draft_reasoning_effort,
            "max_repairs": self.max_repairs,
            "repair_efforts": list(self.repair_efforts),
            **(
                {"drafts": self.drafts, "draft_passages": self.draft_passages}
                if self.drafts > 1
                else {}
            ),
            **({"brief_drafts": True} if self.brief_drafts else {}),
        }

    def decide(self, input: Any, questions: list[dict[str, Any]]) -> DecisionResult:
        reason = self.unavailable_reason
        if reason:
            raise DecisionUnavailable(reason)
        if self.api == "systemone" and not foundry.is_foundry_url(self.base):
            reason = "System One needs a Foundry resource in assistant.decisions.base_url"
            with _UNAVAILABLE_LOCK:
                _UNAVAILABLE[(self.endpoint, self.model)] = reason
            raise DecisionUnavailable(reason)
        _validate(questions)
        timeout = self.timeout
        if self.deadline_monotonic is not None:
            remaining = self.deadline_monotonic - time.monotonic()
            if remaining <= 0:
                raise DeadlineExceeded("assistant request deadline exceeded")
            timeout = min(timeout, remaining)
        if self.api == "systemone":
            payload = _systemone.request(self.model, input, questions)
        else:
            payload = {"model": self.model, "input": input, "questions": questions}
        url = self.endpoint
        headers = foundry.credential_headers(url, self.api_key)
        started = time.perf_counter()
        try:
            with _providers.paid_call(self.model, payload, 0, kind="decision"):
                data = _providers._http_json(url, payload, headers, timeout)
                _record_usage(data)
        except ProviderError as exc:
            message = str(exc) or type(exc).__name__
            if message.startswith(_PERMANENT):
                with _UNAVAILABLE_LOCK:
                    _UNAVAILABLE[(url, self.model)] = _short(message)
            if self.deadline_monotonic is not None and time.monotonic() >= self.deadline_monotonic:
                raise DeadlineExceeded("assistant request deadline exceeded") from None
            self.last_failure = _short(message)
            raise DecisionUnavailable(self.last_failure) from exc
        finally:
            from pheasant.request_budget import record_active_timing

            record_active_timing(
                "decision_request", time.perf_counter() - started, model=self.model
            )
        seconds = time.perf_counter() - started
        if self.api == "systemone":
            data = _systemone.answers(data, questions)
        usage = data.get("usage") if isinstance(data, dict) else None
        input_tokens = None
        if isinstance(usage, dict):
            if isinstance(usage.get("input_tokens"), int):
                input_tokens = int(usage["input_tokens"])
        return DecisionResult(answers=_parse(data), seconds=seconds, input_tokens=input_tokens)


def _record_usage(data: Any) -> None:
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return
    details = usage.get("input_tokens_details") or {}
    _providers._record_usage(
        usage.get("input_tokens"),
        usage.get("output_tokens"),
        cached_input_tokens=details.get("cached_tokens"),
        kind="decision",
        cached_included=True,
    )


def _managed_identity() -> bool:
    from pheasant.security import entra

    return entra.managed_identity_available()


def _short(message: str) -> str:
    message = " ".join(message.split())
    return message if len(message) <= 160 else message[:157] + "…"


def resolve_decider(
    settings: Any, llm: Any, env: dict[str, str], *, mode: str | None = None
) -> Decider | None:
    if settings is None or not getattr(settings, "enabled", True):
        return None
    decisions = getattr(settings, "decisions", None)
    requested = str(mode or "").strip().lower()
    mode = requested if requested in MODES else str(getattr(decisions, "mode", "beta") or "beta")
    if mode == "off":
        return None
    named_env = getattr(decisions, "api_key_env", None)
    base_url = getattr(decisions, "base_url", None)
    source = "environment"
    if named_env:
        api_key = env.get(str(named_env))
    elif llm is not None and getattr(llm, "provider", None) in OPENAI_WIRE:
        api_key = getattr(llm, "api_key", None)
        base_url = base_url or getattr(llm, "base_url", None)
        source = "assistant"
    else:
        api_key = env.get(DEFAULT_API_KEY_ENV)
    if not api_key:
        if not (base_url and foundry.is_foundry_url(base_url) and _managed_identity()):
            return None
        api_key, source = "", "managed_identity"
    return Decider(
        api_key=str(api_key),
        model=str(getattr(decisions, "model", None) or DEFAULT_MODEL),
        base_url=base_url,
        api=str(getattr(decisions, "api", None) or "decisions"),
        timeout=float(getattr(decisions, "timeout_seconds", 10.0) or 10.0),
        mode=mode,
        gates=tuple(getattr(decisions, "gates", None) or DEFAULT_GATES),
        sufficient_threshold=float(getattr(decisions, "sufficient_threshold", 0.25)),
        relevant_threshold=float(getattr(decisions, "relevant_threshold", 0.2)),
        accept_threshold=float(getattr(decisions, "accept_threshold", 0.55)),
        citation_threshold=getattr(decisions, "citation_threshold", None),
        prune_min_keep=int(getattr(decisions, "prune_min_keep", 3)),
        draft_reasoning_effort=getattr(decisions, "draft_reasoning_effort", "low"),
        max_repairs=int(getattr(decisions, "max_repairs", 1)),
        repair_efforts=tuple(getattr(decisions, "repair_efforts", DEFAULT_REPAIR_EFFORTS) or ()),
        drafts=int(getattr(decisions, "drafts", 1) or 1),
        draft_passages=str(getattr(decisions, "draft_passages", "shared") or "shared"),
        brief_drafts=bool(getattr(decisions, "brief_drafts", False)),
        source=source,
        context_tokens=int(getattr(decisions, "context_tokens", 32_768) or 32_768),
    )


def record(gate: str, outcome: str, seconds: float | None = None) -> None:
    from pheasant.telemetry import metrics

    metrics.REGISTRY.inc("pheasant_assistant_decision_total", gate=gate, outcome=outcome)
    if seconds is not None:
        metrics.REGISTRY.observe("pheasant_assistant_decision_seconds", seconds, gate=gate)


def record_shadow(gate: str, agree: bool) -> None:
    from pheasant.telemetry import metrics

    metrics.REGISTRY.inc(
        "pheasant_assistant_decision_shadow_total",
        gate=gate,
        agreement="agree" if agree else "disagree",
    )


def choose_threshold(
    samples: list[tuple[float, bool]],
    *,
    false_positive_cost: float = 1.0,
    false_negative_cost: float = 1.0,
) -> dict[str, Any]:
    if not samples:
        return {"threshold": None, "reason": "no labelled samples"}
    positives = sum(1 for _, label in samples if label)
    negatives = len(samples) - positives
    cuts = sorted({0.0, 1.000001, *(round(p, 6) for p, _ in samples)})
    best: dict[str, Any] | None = None
    for cut in cuts:
        fp = sum(1 for p, label in samples if p >= cut and not label)
        fn = sum(1 for p, label in samples if p < cut and label)
        cost = fp * false_positive_cost + fn * false_negative_cost
        row = {
            "threshold": min(cut, 1.0),
            "cost": cost,
            "false_positives": fp,
            "false_negatives": fn,
            "accuracy": (len(samples) - fp - fn) / len(samples),
        }
        if (
            best is None
            or cost < best["cost"]
            or (cost == best["cost"] and abs(cut - 0.5) < abs(best["threshold"] - 0.5))
        ):
            best = row
    assert best is not None
    best.update({"samples": len(samples), "positives": positives, "negatives": negatives})
    return best
