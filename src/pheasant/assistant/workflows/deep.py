from __future__ import annotations

from typing import Any

from pheasant.assistant import routing
from pheasant.assistant.workflows import WorkflowStep
from pheasant.telemetry import answer_spend

DEEP_DEFAULTS: dict[str, Any] = {
    "max_rounds": 6,
    "planned_queries": 10,
    "followup_queries": 4,
    "staged_retrieval": False,
    "defer_graph_until_insufficient": False,
    "combine_grade_and_answer": False,
    "grade_evidence": True,
    "per_query_results": 12,
    "max_context_passages": 48,
    "passages_per_document": "auto",
    "document_fraction": 0.25,
    "document_floor": 2,
    "document_window_share": 0.75,
    "scale_document_chars": True,
    "expand_per_node": 4,
    "max_sections": 8,
    "section_output_tokens": 2000,
    "outline_output_tokens": 1200,
    "section_concurrency": 4,
    "deadline_seconds": 300,
}

CHARS_PER_TOKEN = 3.5
SECTION_OVERHEAD_TOKENS = 1500


def active(state: dict) -> bool:
    return state.get("intent") != "compose" and routing.deep_research(
        str(state.get("depth") or ""), str(state.get("depth_by") or "")
    )


def apply(options: dict[str, Any]) -> dict[str, Any]:
    merged = dict(options)
    merged.update(DEEP_DEFAULTS)
    merged.update(options.get("deep_options") or {})
    merged["research"] = "deep"
    return merged


def projected_write_cost(model: str | None, passages: list, options: dict) -> float:
    from pheasant.telemetry.spend import GUARD

    window = passages[: int(options.get("max_context_passages") or 48)]
    previews = sum(len(str(getattr(p, "snippet", "") or "")) for p in window)
    hydrated = len(window) * int(options.get("chars_per_passage") or 4000)
    sections = int(options.get("max_sections") or 8)
    read = int((previews + hydrated) / CHARS_PER_TOKEN) + SECTION_OVERHEAD_TOKENS * (sections + 1)
    written = sections * int(options.get("section_output_tokens") or 2000) + int(
        options.get("outline_output_tokens") or 1200
    )
    micros = GUARD.call_micros(model, read, written, 0)
    return (micros or 0) / 1_000_000


def stop_reason(state: dict, update: dict, ctx: dict, options: dict) -> str | None:
    grade = update.get("grade") or state.get("grade") or {}
    if grade.get("sufficient"):
        return None
    passages = update.get("passages", state.get("passages")) or []
    if not passages:
        return "no matching passages were found in the searched scope"
    if update.get("no_new_evidence", state.get("no_new_evidence")):
        return "another round found nothing new; answering from what the knowledge base holds"
    spend = answer_spend.current()
    if spend is not None and spend.enforced:
        llm = ctx.get("llm")
        projected = projected_write_cost(getattr(llm, "model_id", None), passages, options)
        if spend.wrap_up(projected):
            return (
                f"wrapping up: research spent {spend.money()} and writing is projected at "
                f"{spend.money(projected)}, within 5% of this answer's "
                f"{spend.money(spend.limit)} limit"
            )
    return None


def section_allowed() -> str | None:
    spend = answer_spend.current()
    if spend is not None and spend.reached():
        return f"this answer's {spend.money(spend.limit)} limit was reached"
    return None


def summary_step(spend: answer_spend.AnswerSpend | None) -> str | None:
    if spend is None:
        return None
    if not spend.enforced:
        return "deep research; spend not limited (usage metering is off or no limit is set)"
    detail = f"deep research spent {spend.money()} of its {spend.money(spend.limit)} limit"
    if spend.unpriced:
        detail += f"; {', '.join(sorted(spend.unpriced))} had no stated price and counted nothing"
    return detail


def after_grade(state: dict, update: dict, ctx: dict, options: dict) -> dict:
    if not active(state):
        return update
    reason = stop_reason(state, update, ctx, options)
    if not reason:
        return update
    steps = list(update.get("steps") or state.get("steps") or [])
    steps.append(WorkflowStep(name="research", detail=f"stopped: {reason}"))
    return {**update, "research_stop": reason, "steps": steps}


def finish(final: dict, route: dict) -> list:
    steps = list(final.get("steps", []))
    if active(final):
        route["research"] = "deep"
        closing = summary_step(answer_spend.current())
        if closing:
            steps.append(WorkflowStep(name="research", detail=closing))
    return steps


def most_rounds(options: dict) -> int:
    return max(
        int(options.get("max_rounds") or 1),
        int(DEEP_DEFAULTS["max_rounds"]),
        int((options.get("deep_options") or {}).get("max_rounds") or 0),
    )
