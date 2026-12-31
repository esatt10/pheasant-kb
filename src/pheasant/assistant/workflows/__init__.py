from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from typing import Any, Protocol, runtime_checkable

from pheasant import stage_clock

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "pheasant.agent_workflows"


@dataclass
class WorkflowRequest:
    question: str
    mode: str = "hybrid"
    max_results: int = 8
    source_name: str | None = None
    principal: str | None = None
    principal_groups: list[str] = field(default_factory=list)
    options: dict[str, Any] = field(default_factory=dict)
    on_step: Callable[[WorkflowStep], None] | None = None
    on_draft: Callable[[str], None] | None = None
    history: list[Any] = field(default_factory=list)
    search_question: str | None = None
    decider: Any = None

    def show(self, passages: list[Any]) -> None:
        if not passages:
            return
        stage_clock.mark(stage_clock.FIRST_PASSAGES)
        from pheasant.assistant import after_answer
        from pheasant.assistant.shown_passages import shown

        after = after_answer.current()
        if after is None or after.on_passages is None:
            return
        try:
            after.on_passages(shown(passages))
        except Exception:  # pragma: no cover - progress is never load-bearing
            logger.debug("passages callback failed", exc_info=True)

    def report(self, step: WorkflowStep) -> None:
        if self.on_step is None:
            return
        try:
            self.on_step(step)
        except Exception:  # pragma: no cover - progress is never load-bearing
            logger.debug("progress callback failed", exc_info=True)


@dataclass
class WorkflowStep:
    name: str
    detail: str
    passages: int = 0
    duration_seconds: float | None = None
    input_tokens: int | None = 0
    output_tokens: int | None = 0
    cached_input_tokens: int | None = None
    reasoning_tokens: int | None = None
    provider_calls: int | None = None
    provider_retries: int | None = None
    model: str | None = None
    fanout_timings: list[dict[str, Any]] = field(default_factory=list)


def step_payload(step: WorkflowStep) -> dict[str, Any]:
    return {
        "name": step.name,
        "detail": step.detail,
        "passages": step.passages,
        "duration_seconds": step.duration_seconds,
        "input_tokens": step.input_tokens,
        "output_tokens": step.output_tokens,
        "cached_input_tokens": step.cached_input_tokens,
        "reasoning_tokens": step.reasoning_tokens,
        "provider_calls": step.provider_calls,
        "provider_retries": step.provider_retries,
        "model": step.model,
        "fanout_timings": step.fanout_timings,
    }


@dataclass
class WorkflowResult:
    answer: str
    citations: list[dict] = field(default_factory=list)
    retrieved_evidence_ids: list[str] = field(default_factory=list)
    facts: list[dict] = field(default_factory=list)
    focus_node_ids: list[str] = field(default_factory=list)
    mode: str = "extractive"
    provider: str | None = None
    model: str | None = None
    error: str | None = None
    search_mode: str = "hybrid"
    counts: dict[str, Any] = field(default_factory=dict)
    steps: list[WorkflowStep] = field(default_factory=list)
    workflow: str = "simple"
    figures: list[dict] = field(default_factory=list)
    route: dict[str, Any] = field(default_factory=dict)
    decisions: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class Workflow(Protocol):
    def run(self, request: WorkflowRequest, retriever: Any, llm: Any) -> WorkflowResult: ...


_programmatic: dict[str, Any] = {}
_entry_point_cache: dict[str, Any] | None = None


def register_workflow(name: str, factory: Any) -> None:
    if not name or not isinstance(name, str):
        raise ValueError("workflow name must be a non-empty string")
    if not (callable(factory) or hasattr(factory, "run")):
        raise TypeError(
            f"{factory!r} is not usable as a workflow: pass a class, a factory "
            "callable, or an object with a .run(request, retriever, llm) method"
        )
    _programmatic[name] = factory


def _load_entry_points() -> dict[str, Any]:
    global _entry_point_cache
    if _entry_point_cache is None:
        loaded: dict[str, Any] = {}
        for ep in entry_points(group=ENTRY_POINT_GROUP):
            try:
                loaded[ep.name] = ep.load()
            except Exception:
                logger.warning("agent workflow plugin %r failed to import; skipping", ep.name)
        _entry_point_cache = loaded
    return _entry_point_cache


def _builtins() -> dict[str, Any]:
    from pheasant.assistant.workflows.simple import SimpleWorkflow

    registry: dict[str, Any] = {"simple": SimpleWorkflow}
    if langgraph_available():
        from pheasant.assistant.workflows.agentic import (
            AgenticWorkflow,
            KnowledgeSummaryWorkflow,
        )

        registry["agentic"] = AgenticWorkflow
        registry["knowledge-summary"] = KnowledgeSummaryWorkflow
    return registry


BUILTIN_WORKFLOWS = ("knowledge-summary", "agentic", "simple")


def langgraph_available() -> bool:
    from importlib.util import find_spec

    try:
        return find_spec("langgraph") is not None
    except (ImportError, ValueError):  # pragma: no cover - defensive
        return False


def get_workflow(name: str) -> Any | None:
    if name in _programmatic:
        return _programmatic[name]
    plugins = _load_entry_points()
    if name in plugins:
        return plugins[name]
    return _builtins().get(name)


def list_workflows() -> list[dict[str, Any]]:
    described = {
        "knowledge-summary": (
            "Knowledge summary",
            "The agentic graph pinned to summarising: reads more files, less of each, "
            "and answers with what things are and how they fit together. Pick it to "
            "orient yourself in a corpus.",
        ),
        "agentic": (
            "Agentic (LangGraph)",
            "Reads each question as a knowledge summary or a how-to and plans "
            "accordingly, searches every mode, walks the graph for related material, "
            "grades its own evidence and retries when it is thin, then verifies citations. "
            "With an OpenAI key, grading and answer acceptance run through the Decisions "
            "API (beta; assistant.decisions.mode: off restores the model-written grade).",
        ),
        "simple": (
            "Single pass",
            "One retrieval, one model call. Fast, predictable, no extra dependencies.",
        ),
    }
    names = set(_builtins()) | set(_load_entry_points()) | set(_programmatic)
    ordered = [name for name in BUILTIN_WORKFLOWS if name in names]
    ordered += sorted(name for name in names if name not in BUILTIN_WORKFLOWS)
    out = []
    for name in ordered:
        label, description = described.get(name, (name, "Custom workflow."))
        out.append(
            {
                "name": name,
                "label": label,
                "description": description,
                "builtin": name in BUILTIN_WORKFLOWS,
            }
        )
    return out


def resolve_workflow_name(configured: str | None, *, has_llm: bool) -> str:
    configured = (configured or "auto").strip() or "auto"
    if configured != "auto":
        return configured
    if has_llm and langgraph_available():
        return "agentic"
    return "simple"


def build_workflow(name: str) -> Workflow:
    factory = get_workflow(name)
    if factory is None:
        available = ", ".join(entry["name"] for entry in list_workflows())
        logger.warning(
            "unknown assistant workflow %r; falling back to simple (have: %s)", name, available
        )
        from pheasant.assistant.workflows.simple import SimpleWorkflow

        return SimpleWorkflow()
    if hasattr(factory, "run") and not isinstance(factory, type):
        return factory
    return factory()


def reset_workflow_registry() -> None:
    global _entry_point_cache
    _programmatic.clear()
    _entry_point_cache = None


__all__ = [
    "BUILTIN_WORKFLOWS",
    "ENTRY_POINT_GROUP",
    "Workflow",
    "WorkflowRequest",
    "WorkflowResult",
    "WorkflowStep",
    "build_workflow",
    "get_workflow",
    "langgraph_available",
    "list_workflows",
    "register_workflow",
    "reset_workflow_registry",
    "resolve_workflow_name",
    "step_payload",
]
