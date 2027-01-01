from __future__ import annotations

import logging
import re
import time
from typing import Any

from pheasant.assistant import conversation, longform, routing
from pheasant.assistant.chat import (
    CONTENT_DEFAULTS,
    INTENTS,
    build_prompt,
    classify_intent,
    extractive_answer,
    hydrate_citations,
    mark_used_citations,
    passages_to_citations,
    short_reason,
    system_prompt_for,
)
from pheasant.assistant.document_assembly import read_detail, reading_question
from pheasant.assistant.providers import OPENAI_WIRE, ProviderError, collect_token_usage
from pheasant.assistant.replies import json_object
from pheasant.assistant.retrieval import skip_note
from pheasant.assistant.workflows import (
    WorkflowRequest,
    WorkflowResult,
    WorkflowStep,
    decision_gates,
    deep,
    racing_drafts,
)
from pheasant.assistant.workflows.agentic_prompts import (
    GRADER_CRITERIA,
    GRADER_SYSTEM,
    PLANNER_DEEP_RULE,
    PLANNER_SYSTEM,
)
from pheasant.assistant.workflows.compose import (
    COMPOSE_DEFAULTS,
    PLANNER_COMPOSE_RULE,
    REVISE_RULE,
    document_sizes,
    documents_in_scope,
    own_pages_first,
    review_artifact,
    revision_draft,
    synthesis_window,
)
from pheasant.assistant.workflows.evidence import checked_markers
from pheasant.assistant.workflows.evidence import gather as gather_evidence
from pheasant.config import model_abilities
from pheasant.search import media_hits
from pheasant.stage_clock import stage

logger = logging.getLogger(__name__)

DEFAULTS: dict[str, Any] = {
    "intent": "auto",
    "depth": "auto",
    "max_rounds": 3,
    "combine_grade_and_answer": False,
    "defer_graph_until_insufficient": False,
    "staged_retrieval": False,
    "retrieval_modes": ["text", "vector"],
    "expand_graph": True,
    "expand_depth": 2,
    "expand_per_node": 4,
    "per_query_results": 8,
    "max_context_passages": 12,
    "synthesis_passages": None,
    "grade_evidence": True,
    "grader_model": None,
    "verify_citations": True,
    "max_facts": 12,
    "planned_queries": 3,
    "followup_queries": 2,
    "passages_per_document": None,
    "compose_options": {},
    "deep_options": {},
    **CONTENT_DEFAULTS,
}

INTENT_PROFILES: dict[str, dict[str, Any]] = {
    "knowledge": {
        "per_query_results": 6,
        "max_context_passages": 12,
        "expand_graph": True,
        "expand_per_node": 3,
        "passage_chars": 5000,
    },
    "procedural": {
        "per_query_results": 8,
        "max_context_passages": 8,
        "expand_graph": True,
        "expand_per_node": 2,
        "passage_chars": 9000,
    },
}


class AgentState(decision_gates.DecisionState, total=False):
    question: str
    options: dict
    explicit_options: list[str]
    intent: str
    depth: str
    depth_why: str
    depth_by: str
    history: list
    search_question: str
    capabilities: Any
    queries: list[str]
    searched_queries: list[str]
    modes: list[str]
    passages: list
    retrieval_rounds: int
    round_start_evidence_ids: list[str]
    no_new_evidence: bool
    research_stop: str
    round: int
    fallback_done: bool
    graph_fallback_done: bool
    broadening_grade_pending: bool
    plan_notes: list[str]
    grade: dict
    next_queries: list[str]
    combined_answer: str
    combined_error: str
    citations: list[dict]
    facts: list[dict]
    figures: list[dict]
    answer: str
    answer_mode: str
    error: str | None
    steps: list[WorkflowStep]


def resolve_options(state: AgentState) -> dict:
    options = dict(state.get("options") or {})
    profile = INTENT_PROFILES.get(str(state.get("intent") or ""), {})
    explicit = set(state.get("explicit_options") or ())
    for key, value in profile.items():
        if key not in explicit:
            options[key] = value
    options = routing.depth_options(str(state.get("depth") or "short"), options, explicit)
    options = deep.apply(options) if deep.active(state) else options
    if state.get("intent") == "compose":
        options.update(COMPOSE_DEFAULTS)
        options.update(options.get("compose_options") or {})
    floor = int(options.get("min_context_passages") or 0)
    options["max_context_passages"] = max(int(options["max_context_passages"]), floor)
    return options


def _defer_graph_for_request(state: AgentState, ctx: dict, options: dict) -> bool:
    return bool(
        options.get("defer_graph_until_insufficient")
        and options.get("staged_retrieval")
        and (options.get("combine_grade_and_answer") or decision_gates.active(ctx, "sufficiency"))
        and options.get("grade_evidence")
        and int(options.get("max_rounds") or 0) >= 2
        and "hybrid" in (options.get("retrieval_modes") or [])
        and state.get("depth") != "long"
        and (state.get("options") or {}).get("visual") in {None, "none"}
        and not ctx.get("custom_nodes")
        and ctx.get("llm") is not None
    )


INTENT_LABELS = {
    "knowledge": "knowledge summary",
    "procedural": "procedural steps and examples",
    "compose": "composed artifact",
}


def classify_node(state: AgentState, ctx: dict) -> dict:
    configured = str((state.get("options") or {}).get("intent") or "auto").strip().lower()
    if configured in INTENTS:
        pinned_by = (state.get("options") or {}).get("intent_pinned_by")
        intent, why = configured, str(pinned_by or "pinned by configuration")
    else:
        intent, why = classify_intent(state["question"])
    depth, depth_why, depth_by = routing.classify_depth(
        state["question"], (state.get("options") or {}).get("depth")
    )
    length = "" if depth == "short" else f"; {depth} answer ({depth_why})"
    return {
        "intent": intent,
        "depth": depth,
        "depth_why": depth_why,
        "depth_by": depth_by,
        "steps": [
            *state.get("steps", []),
            WorkflowStep(name="classify", detail=f"{INTENT_LABELS[intent]} — {why}{length}"),
        ],
    }


def plan_node(state: AgentState, ctx: dict) -> dict:
    retriever, llm = ctx["retriever"], ctx.get("planner_llm", ctx["llm"])
    options = resolve_options(state)
    capabilities = state.get("capabilities") or retriever.capabilities()
    question = state["question"]
    round_index = state.get("round", 0)
    intent = str(state.get("intent") or "knowledge")

    available = [m for m in options["retrieval_modes"] if m in capabilities.modes]
    if not available:
        available = ["hybrid"]
    if options.get("staged_retrieval") and state.get("fallback_done") and "hybrid" in available:
        available = ["hybrid"]

    previous = state.get("grade") or {}
    followups = previous.get("next_queries") or (
        [previous["next_query"]] if previous.get("next_query") else []
    )
    if (
        round_index > 0
        and _defer_graph_for_request(state, ctx, options)
        and not state.get("graph_fallback_done")
        and "hybrid" in capabilities.modes
    ):
        searched = {_query_key(query) for query in state.get("searched_queries", [])}
        novel = [str(query) for query in followups if _query_key(str(query)) not in searched]
        queries = _dedupe(novel)[:2] or [state.get("search_question") or question]
        return {
            "queries": queries,
            "modes": ["hybrid"],
            "graph_fallback_done": True,
            "round_start_evidence_ids": [
                passage.key() for passage in state.get("passages", []) if passage.key()
            ],
            "capabilities": capabilities,
            "steps": [
                *state.get("steps", []),
                WorkflowStep(
                    name="replan",
                    detail="direct evidence was insufficient; searching the graph arm",
                ),
            ],
        }
    if round_index > 0 and followups:
        searched = {_query_key(query) for query in state.get("searched_queries", [])}
        followups = [query for query in followups if _query_key(str(query)) not in searched]
        return {
            "queries": _dedupe([str(query) for query in followups])[
                : max(1, int(options.get("followup_queries") or 2))
            ],
            "round_start_evidence_ids": [
                passage.key() for passage in state.get("passages", []) if passage.key()
            ],
            "modes": available,
            "capabilities": capabilities,
            "plan_notes": [*state.get("plan_notes", []), f"refined: {', '.join(followups)}"],
            "steps": [
                *state.get("steps", []),
                WorkflowStep(
                    name="replan",
                    detail=f"evidence was thin ({previous.get('missing', 'unclear')}); "
                    f"searching for “{', '.join(followups)}”",
                ),
            ],
        }

    history = state.get("history") or []
    searched = state.get("search_question") or question
    queries = [searched]
    notes = "asked as-is" if searched == question else "follow-up, searched in context"
    steps = list(state.get("steps", []))
    depth = str(state.get("depth") or "short")
    depth_update: dict = {}
    planned_queries = max(1, int(options.get("planned_queries") or 3))
    if llm is not None:
        planner_system = PLANNER_SYSTEM.replace("{planned_queries}", str(planned_queries))
        corpus = capabilities.as_prompt_context()
        if intent == "compose":
            planner_system += PLANNER_COMPOSE_RULE
            corpus += documents_in_scope(retriever)
        elif deep.active(state):
            planner_system += PLANNER_DEEP_RULE.replace("{planned_queries}", str(planned_queries))
        raw = llm.try_complete(
            planner_system,
            f"{corpus}\n\n"
            f"{conversation.history_block(history)}"
            f"First reading of the question: {intent}, {depth} answer\n"
            f"Question: {question}"
            + (f"\nStandalone form: {searched}" if searched != question else ""),
            max_output_tokens=max(400, 60 * planned_queries + 160),
            json_mode=True,
        )
        parsed = _parse_json(raw)
        if parsed is None:
            notes = f"planner unavailable ({_why_not(llm, raw)}); {notes}"
        if parsed:
            candidates = parsed.get("queries")
            planned = (
                [q.strip() for q in candidates if isinstance(q, str) and q.strip()]
                if isinstance(candidates, list)
                else []
            )
            if planned:
                queries = _dedupe([searched, *planned])[: planned_queries + 1]
                notes = "planned by the model — " + (
                    "original question plus distinct targeted searches"
                    if len(queries) > 1
                    else "original question only"
                )
            modes = parsed.get("modes")
            planned_modes = (
                list(
                    dict.fromkeys(
                        m for m in modes if isinstance(m, str) and m in capabilities.modes
                    )
                )
                if isinstance(modes, list)
                else []
            )
            if planned_modes and "retrieval_modes" not in state.get("explicit_options", []):
                available = planned_modes
            planned_intent = str(parsed.get("intent") or "").strip().lower()
            pinned = str(options.get("intent") or "auto").lower() in INTENTS
            if planned_intent in INTENTS and planned_intent != intent and not pinned:
                steps.append(
                    WorkflowStep(
                        name="reclassify",
                        detail=f"planner read this as {INTENT_LABELS[planned_intent]} instead",
                    )
                )
                intent = planned_intent
            planned_depth = str(parsed.get("depth") or "").strip().lower()
            if (
                planned_depth in routing.DEPTHS
                and planned_depth != depth
                and state.get("depth_by") == "rule"
            ):
                steps.append(
                    WorkflowStep(
                        name="reclassify", detail=f"planner read this as a {planned_depth} answer"
                    )
                )
                depth_update = {
                    "depth": planned_depth,
                    "depth_why": "the planner's reading",
                    "depth_by": "planner",
                }

    return {
        **depth_update,
        "intent": intent,
        "queries": queries,
        "modes": available,
        "capabilities": capabilities,
        "plan_notes": [*state.get("plan_notes", []), notes],
        "steps": [
            *steps,
            WorkflowStep(
                name="plan",
                detail=f"{notes} → {len(queries)} quer{'y' if len(queries) == 1 else 'ies'} "
                f"across {', '.join(available)}",
            ),
        ],
    }


def retrieve_node(state: AgentState, ctx: dict) -> dict:
    retriever = ctx["retriever"]
    request: WorkflowRequest = ctx["request"]
    options = resolve_options(state)
    planned = bool(state.get("queries"))
    queries = state.get("queries") or [state.get("search_question") or state["question"]]
    configured_modes = list(options.get("retrieval_modes") or ["hybrid"])
    fast_modes = [mode for mode in configured_modes if mode in {"graph", "vector"}]
    staged_retrieval = bool(options.get("staged_retrieval"))
    if (
        not planned
        and _defer_graph_for_request(state, ctx, options)
        and "hybrid" in configured_modes
    ):
        available = ctx["retriever"].modes()
        first_pass_modes = [mode for mode in ("text", "vector") if mode in available]
        if not first_pass_modes:
            first_pass_modes = ["hybrid"]
    elif staged_retrieval and "hybrid" in configured_modes:
        first_pass_modes = ["hybrid"]
    else:
        first_pass_modes = (
            (fast_modes or configured_modes) if staged_retrieval else configured_modes
        )
    modes = state.get("modes") if planned else (first_pass_modes or ["hybrid"])
    modes = list(modes or ["hybrid"])
    fanout_timings: list[dict[str, Any]] = []

    found = retriever.multi_search(
        queries,
        modes=modes,
        limit=int(options["per_query_results"]),
        source_name=request.source_name,
        principal=request.principal,
        principal_groups=request.principal_groups,
        on_fanout=fanout_timings.append,
    )
    merged = _merge_passages(state.get("passages", []), found)
    carried = conversation.carried_question(state.get("history") or [])
    searched_queries = [*state.get("searched_queries", []), *queries]
    if carried and state.get("search_question") and not state.get("round"):
        merged = conversation.carry(
            merged,
            retriever.multi_search(
                [carried],
                modes=modes,
                limit=int(options["per_query_results"]),
                source_name=request.source_name,
                principal=request.principal,
                principal_groups=request.principal_groups,
                on_fanout=fanout_timings.append,
                query_label="prior question",
            ),
        )
        searched_queries.append(carried)
    return {
        "passages": merged,
        "queries": queries,
        "searched_queries": _dedupe(searched_queries),
        "retrieval_rounds": int(state.get("retrieval_rounds", 0)) + 1,
        "modes": modes,
        "fallback_done": (
            not staged_retrieval
            or "hybrid" in modes
            or not any(mode in {"graph", "vector"} for mode in modes)
        ),
        "steps": [
            *state.get("steps", []),
            WorkflowStep(
                name="retrieve",
                detail=f"{len(found)} passages from {len(queries)} "
                f"quer{'y' if len(queries) == 1 else 'ies'} "
                f"across {', '.join(modes)}{skip_note(retriever)}",
                passages=len(found),
                fanout_timings=fanout_timings,
            ),
        ],
    }


def broaden_node(state: AgentState, ctx: dict) -> dict:
    retriever = ctx["retriever"]
    request: WorkflowRequest = ctx["request"]
    options = resolve_options(state)
    queries = state.get("queries") or [state.get("search_question") or state["question"]]
    searched_modes = set(state.get("modes") or [])
    modes = [mode for mode in ("text", "vector", "graph") if mode not in searched_modes]
    fanout_timings: list[dict[str, Any]] = []
    found = (
        retriever.multi_search(
            queries,
            modes=modes,
            limit=int(options["per_query_results"]),
            source_name=request.source_name,
            principal=request.principal,
            principal_groups=request.principal_groups,
            on_fanout=fanout_timings.append,
        )
        if modes
        else []
    )
    merged = _merge_passages(state.get("passages", []), found)
    carried = conversation.carried_question(state.get("history") or [])
    if carried and state.get("search_question") and not state.get("round"):
        extra = retriever.multi_search(
            [carried],
            modes=modes,
            limit=int(options["per_query_results"]),
            source_name=request.source_name,
            principal=request.principal,
            principal_groups=request.principal_groups,
            on_fanout=fanout_timings.append,
            query_label="prior question",
        )
        merged = conversation.carry(merged, extra)
    previous_modes = ", ".join(state.get("modes") or ["graph", "vector"])
    added_modes = ", ".join(modes) or "no additional modes"
    return {
        "passages": merged,
        "modes": modes,
        "fallback_done": True,
        "broadening_grade_pending": True,
        "steps": [
            *state.get("steps", []),
            WorkflowStep(
                name="broaden",
                detail=(
                    f"{previous_modes} evidence was insufficient; searched remaining modes: "
                    f"{added_modes}{skip_note(retriever)}"
                ),
                passages=len(found),
                fanout_timings=fanout_timings,
            ),
        ],
    }


def expand_node(state: AgentState, ctx: dict) -> dict:
    retriever = ctx["retriever"]
    options = resolve_options(state)
    passages = state.get("passages", [])
    if _defer_graph_for_request(state, ctx, options) and not state.get("graph_fallback_done"):
        return _expansion_result(state, passages, [], "graph expansion deferred until needed")
    if not options["expand_graph"]:
        return _expansion_result(state, passages, [], "graph expansion is disabled")
    if not passages:
        return _expansion_result(state, passages, [], "no direct evidence to expand")
    related = retriever.expand(
        passages[:4],
        depth=int(options["expand_depth"]),
        per_node=int(options["expand_per_node"]),
    )
    if not related:
        return _expansion_result(state, passages, [], "no authorized graph neighbors found")
    return _expansion_result(
        state, passages, related, f"followed graph edges to {len(related)} related document(s)"
    )


def _expansion_result(
    state: AgentState, passages: list, related: list, detail: str
) -> dict[str, Any]:
    merged = _merge_passages(passages, related) if related else passages
    baseline = set(state.get("round_start_evidence_ids", []))
    current = {passage.key() for passage in merged if passage.key()}
    no_new_evidence = bool(
        state.get("round", 0) > 0
        and state.get("round_start_evidence_ids") is not None
        and not (current - baseline)
    )
    if no_new_evidence:
        detail += "; follow-up added no new evidence"
    return {
        "passages": merged,
        "no_new_evidence": no_new_evidence,
        "steps": [
            *state.get("steps", []),
            WorkflowStep(
                name="expand",
                detail=detail,
                passages=len(related),
            ),
        ],
    }


def grade_node(state: AgentState, ctx: dict) -> dict:
    options = resolve_options(state)
    gated = decision_gates.grade(state, ctx, options)
    update = gated.update or decision_gates.after_classic(
        gated, state, ctx, _grade_classic(state, ctx)
    )
    return deep.after_grade(state, update, ctx, options)


def _grade_classic(state: AgentState, ctx: dict) -> dict:
    options = resolve_options(state)
    if (
        options.get("combine_grade_and_answer")
        and state.get("no_new_evidence")
        and state.get("combined_answer")
    ):
        missing = str((state.get("grade") or {}).get("missing") or "the missing evidence")
        answer = str(state["combined_answer"])
        if "Evidence gap:" not in answer:
            answer += f"\n\nEvidence gap: {missing}; the follow-up added no new evidence."
        return {
            "grade": {"sufficient": False, "missing": missing, "next_queries": []},
            "next_queries": [],
            "answer": answer,
            "combined_answer": answer,
            "answer_mode": state.get("answer_mode", "llm"),
            "steps": [
                *state.get("steps", []),
                WorkflowStep(
                    name="grade_answer",
                    detail="stopped after the follow-up added no new evidence",
                    passages=len(state.get("passages", [])),
                ),
            ],
        }
    if (
        options.get("combine_grade_and_answer")
        and options.get("grade_evidence")
        and state.get("depth") != "long"
        and (state.get("options") or {}).get("visual") in {None, "none"}
        and not ctx.get("custom_nodes")
    ):
        return combined_grade_and_answer_node(state, ctx)
    llm = ctx.get("grader_llm", ctx["llm"])
    passages = state.get("passages", [])
    fallback_grade = bool(state.get("broadening_grade_pending"))
    round_index = state.get("round", 0) + (0 if fallback_grade else 1)

    if not passages:
        return {
            "round": round_index,
            "broadening_grade_pending": False,
            "grade": {"sufficient": False, "missing": "no matching passages", "next_query": ""},
            "steps": [
                *state.get("steps", []),
                WorkflowStep(name="grade", detail="no matching evidence to grade"),
            ],
        }
    if llm is None or not options["grade_evidence"]:
        return {
            "round": round_index,
            "broadening_grade_pending": False,
            "grade": {"sufficient": None, "stop": True, "next_query": ""},
            "steps": [
                *state.get("steps", []),
                WorkflowStep(
                    name="grade",
                    detail="evidence grading skipped"
                    if not options["grade_evidence"]
                    else "no grader model",
                    passages=len(passages),
                ),
            ],
        }

    shapes = ctx["retriever"].metadata([p.node_id for p in passages[:8] if p.node_id])
    evidence = "\n\n".join(
        f"[{i + 1}] {p.title}{_describe(shapes.get(p.node_id or ''))}\n{p.snippet[:500]}"
        for i, p in enumerate(passages[:8])
    )
    if shapes:
        kinds = sorted({str(meta.get("type") or "?") for meta in shapes.values()})
        evidence += f"\n\nResult set: {len(passages)} passage(s), file types: {', '.join(kinds)}"
    raw = llm.try_complete(
        GRADER_SYSTEM + GRADER_CRITERIA.get(str(state.get("intent") or ""), ""),
        f"Question: {state['question']}\n\nPassages:\n{evidence}",
        max_output_tokens=300,
        json_mode=True,
    )
    parsed = _parse_json(raw)
    valid = isinstance(parsed, dict) and isinstance(parsed.get("sufficient"), bool)
    unavailable = None if valid else (_why_not(llm, raw) if parsed is None else "invalid grade")
    parsed = parsed if valid else {}
    query = parsed.get("next_query")
    grade = {
        "sufficient": parsed.get("sufficient"),
        "stop": not valid,
        "missing": str(parsed.get("missing") or ""),
        "next_query": query.strip() if isinstance(query, str) else "",
    }
    detail = "evidence is sufficient"
    if unavailable:
        detail = f"grader unavailable ({unavailable}); answering with what was found"
    elif not grade["sufficient"]:
        detail = f"missing: {grade['missing'] or 'unclear'}"
        if round_index >= int(options["max_rounds"]):
            detail += "; round limit reached"
        elif not _novel_query(grade, state) and (
            not options.get("staged_retrieval") or state.get("fallback_done")
        ):
            detail += "; no new query to try"
    return {
        "round": round_index,
        "broadening_grade_pending": False,
        "grade": grade,
        "steps": [
            *state.get("steps", []),
            WorkflowStep(
                name="grade",
                detail=detail,
                passages=len(passages),
            ),
        ],
    }


def combined_grade_and_answer_node(state: AgentState, ctx: dict) -> dict:
    started = time.perf_counter()
    llm = ctx.get("llm")
    options = resolve_options(state)
    passages = state.get("passages", [])[: int(options["max_context_passages"])]
    passages = _authorship_front_matter_first(state["question"], passages)
    citations = passages_to_citations(passages, int(options["max_context_passages"]))
    round_index = int(state.get("round", 0)) + 1
    if llm is None:
        answer = extractive_answer(state["question"], citations)
        answer += "\n\nEvidence gap: no answer model was available."
        return {
            "round": round_index,
            "grade": {"sufficient": False, "missing": "no model or no matching evidence"},
            "combined_error": "no model or no matching evidence",
            "citations": citations,
            "combined_answer": answer,
            "answer": answer,
            "answer_mode": "extractive",
        }

    try:
        documents = hydrate_citations(
            ctx["retriever"], citations, options, question=reading_question(state)
        )
        facts = ctx["retriever"].facts(
            [item["node_id"] for item in citations if item.get("node_id")],
            int(options["max_facts"]),
        )
        system = (
            system_prompt_for(
                str(state.get("intent") or "knowledge"),
                str(state.get("depth") or "short"),
                form=options.get("form"),
            )
            + "\n\nFirst assess whether the passages contain enough evidence, then answer "
            "in this same reply. Return one JSON object containing boolean "
            '"sufficient", string "answer", string "missing", and array '
            '"next_queries" with at most two distinct search queries. Do not mark '
            "evidence sufficient unless the answer is grounded in cited passages. "
            "Place each citation on the numbered passage that directly states "
            "the claim, even when another passage comes from the same file. "
            'Write "sufficient" before "answer" so a streaming client can show '
            "provisional answer text as it is generated. "
            "If evidence is insufficient, say what is missing and provide only "
            "queries that could find that specific information. When the passages "
            "directly contradict a premise, explain the correction, but do not infer "
            "nonexistence from missing matches. Identify unresolved conflicts and "
            "check every part of the question before marking evidence sufficient."
        )
        word_caps = options.get("answer_max_words") or {"short": 150, "medium": 400}
        word_cap = int(word_caps.get(str(state.get("depth") or "short"), 150))
        system += f" Keep the answer at or below approximately {word_cap} words."
        prompt = build_prompt(
            state["question"],
            citations,
            facts,
            documents,
            history_text=conversation.history_block(state.get("history") or []),
        )
        output_caps = options.get("output_tokens_by_depth") or {"short": 512, "medium": 1024}
        output_cap = int(output_caps.get(str(state.get("depth") or "short"), 1024))
        completion_options: dict[str, Any] = {}
        request = ctx.get("request")
        if (
            request is not None
            and request.on_draft is not None
            and getattr(llm, "provider", None) in OPENAI_WIRE
            and model_abilities.chat(getattr(llm, "model_id", None)).streams_json
        ):
            from pheasant.assistant.streaming import JsonAnswerPreview

            completion_options["on_delta"] = JsonAnswerPreview(request.on_draft)
        parsed = _parse_json(
            llm.complete(
                system,
                prompt,
                max_output_tokens=output_cap,
                json_mode=True,
                **completion_options,
            )
        )
        if (
            not isinstance(parsed, dict)
            or type(parsed.get("sufficient")) is not bool
            or not isinstance(parsed.get("answer"), str)
            or not isinstance(parsed.get("missing"), str)
            or not isinstance(parsed.get("next_queries", []), list)
        ):
            raise ValueError("combined evidence reply did not match its schema")
        if any(not isinstance(query, str) for query in parsed.get("next_queries", [])):
            raise ValueError("combined follow-up queries must be strings")
        if len(parsed.get("next_queries", [])) > 2:
            raise ValueError("combined evidence reply returned more than two follow-up queries")
        answer = parsed["answer"].strip()
        allowed = {str(item["index"]) for item in citations}
        refs = re.findall(r"\[(\d+)\]", answer)
        sufficient = bool(
            parsed["sufficient"] and answer and refs and all(r in allowed for r in refs)
        )
        next_queries = _dedupe(
            [str(query).strip() for query in parsed.get("next_queries", []) if str(query).strip()]
        )[:2]
        if answer and (not refs or any(r not in allowed for r in refs)):
            raise ValueError("combined answer omitted valid evidence citations")
        if not sufficient and not parsed["missing"].strip():
            raise ValueError("an insufficient result must identify the missing evidence")
        if not sufficient and parsed["sufficient"]:
            raise ValueError("combined answer omitted valid evidence citations")
        searched = {_query_key(query) for query in state.get("searched_queries", [])}
        next_queries = [query for query in next_queries if _query_key(query) not in searched]
        missing = parsed["missing"].strip()
        exhausted = round_index >= int(options["max_rounds"])
        graph_fallback = _defer_graph_for_request(state, ctx, options) and not state.get(
            "graph_fallback_done"
        )
        if not sufficient and (exhausted or (not next_queries and not graph_fallback)):
            gap = "Evidence gap: " + (missing or "the available passages are incomplete")
            answer = f"{answer}\n\n{gap}" if answer else gap
            if exhausted:
                next_queries = []
        detail = "combined evidence check and answer"
        if not sufficient:
            detail += f"; missing: {missing or 'evidence is insufficient'}"
        return {
            "round": round_index,
            "grade": {
                "sufficient": sufficient,
                "missing": missing,
                "next_query": next_queries[0] if next_queries else "",
                "next_queries": next_queries,
            },
            "next_queries": next_queries,
            "combined_answer": answer,
            "answer": answer,
            "citations": citations,
            "facts": facts,
            "answer_mode": "llm" if sufficient or answer else "extractive",
            "steps": [
                *state.get("steps", []),
                WorkflowStep(
                    name="grade_answer",
                    detail=detail,
                    passages=len(citations),
                    duration_seconds=time.perf_counter() - started,
                ),
            ],
        }
    except (ProviderError, ValueError) as exc:
        answer = extractive_answer(state["question"], citations, reason=short_reason(str(exc)))
        return {
            "round": round_index,
            "grade": {"sufficient": False, "missing": "combined answer could not be validated"},
            "combined_error": str(exc),
            "combined_answer": answer,
            "answer": answer,
            "error": str(exc),
            "citations": citations,
            "answer_mode": "extractive",
            "steps": [
                *state.get("steps", []),
                WorkflowStep(
                    name="grade_answer",
                    detail="combined reply unavailable or invalid; returned evidence excerpts",
                    passages=len(citations),
                    duration_seconds=time.perf_counter() - started,
                ),
            ],
        }


def synthesize_node(state: AgentState, ctx: dict) -> dict:
    retriever, llm = ctx["retriever"], ctx["llm"]
    options = resolve_options(state)
    intent = str(state.get("intent") or "knowledge")
    depth = str(state.get("depth") or "short")
    ranked = state.get("passages", [])
    if intent == "compose":
        ranked = own_pages_first(ranked, [state["question"], *state.get("searched_queries", [])])
    passages = synthesis_window(ranked, options, document_sizes(retriever, ranked, options))
    draft = decision_gates.prepare_synthesis(state, ctx, options, passages)
    passages, llm = draft.passages, draft.llm
    citations = passages_to_citations(passages, int(options["max_context_passages"]))
    with stage("links"):
        facts, figures, evidence_timings = gather_evidence(
            retriever, citations, options["max_facts"]
        )

    if llm is None or not citations:
        return {
            "citations": citations,
            "facts": facts,
            "figures": figures,
            "answer": extractive_answer(state["question"], citations),
            "answer_mode": "extractive",
        }
    read_started = time.perf_counter()
    with stage("read"):
        documents = hydrate_citations(
            retriever, citations, options, question=reading_question(state)
        )
    read_seconds = time.perf_counter() - read_started
    steps = [*state.get("steps", []), *draft.steps]
    if documents:
        steps.append(
            WorkflowStep(
                name="read",
                detail=read_detail(documents),
                passages=len(documents),
                duration_seconds=read_seconds,
            )
        )
    history_text = conversation.history_block(state.get("history") or [])
    evidence = {"citations": citations, "facts": facts, "figures": figures}
    whole = intent == "compose"
    try:
        if depth == "long" and not whole:
            answer, long_steps = longform.write_long(
                state, ctx, options, documents, history_text, evidence
            )
            steps.extend(long_steps)
        else:
            system = system_prompt_for(
                intent,
                "short" if whole else depth,
                figures=bool(figures),
                form=options.get("form"),
            )

            def asking(shown: list[dict]) -> str:
                return build_prompt(
                    state["question"],
                    shown,
                    facts,
                    documents,
                    history_text=history_text,
                    figures=figures,
                )

            if racing_drafts.wanted(state, ctx, citations):
                finished, step = racing_drafts.write(
                    state,
                    ctx,
                    citations,
                    documents,
                    draft,
                    lambda shown, on_delta: llm.complete(
                        system,
                        asking(shown) + draft.prompt_suffix,
                        max_output_tokens=options.get("max_output_tokens"),
                        **({"on_delta": on_delta} if on_delta else {}),
                    ),
                )
                step.fanout_timings = evidence_timings
                return {**evidence, "answer_mode": "llm", "steps": [*steps, step], **finished}
            prompt = asking(citations)
            earlier = revision_draft(options) if whole else ""
            answer = llm.complete(
                system + (REVISE_RULE if earlier else ""),
                prompt
                + draft.prompt_suffix
                + (f"\n\nDRAFT TO CORRECT:\n{earlier}" if earlier else ""),
                max_output_tokens=options.get("max_output_tokens"),
                **({"on_delta": draft.on_delta} if draft.on_delta else {}),
            )
            steps.append(
                WorkflowStep(
                    name="synthesize",
                    detail=f"wrote a {INTENT_LABELS[intent]} answer from {len(citations)} passages"
                    + (f" of {len(documents)} documents" if whole and documents else "")
                    + ("" if depth == "short" or whole else f" ({depth})")
                    + (f" at {draft.effort} effort" if draft.effort else ""),
                    passages=len(citations),
                    fanout_timings=evidence_timings,
                )
            )
            if whole and options.get("compose_review", True) and documents:
                answer = review_artifact(state, ctx, options, answer, documents, system, prompt)
                steps.extend(answer.steps)
                answer = answer.text
        finished = decision_gates.finish_synthesis(state, ctx, answer, citations, documents, draft)
        return {**evidence, "answer_mode": "llm", "steps": steps, **finished}
    except ProviderError as exc:
        return {
            **evidence,
            "answer": extractive_answer(
                state["question"], citations, reason=short_reason(str(exc))
            ),
            "answer_mode": "extractive",
            "error": str(exc),
            "pending_gap": "",
            "steps": [
                *steps,
                WorkflowStep(
                    name="synthesize",
                    detail="model unavailable; returned extracted passages",
                    passages=len(citations),
                    fanout_timings=evidence_timings,
                ),
            ],
        }


def verify_node(state: AgentState, ctx: dict) -> dict:
    options = resolve_options(state)
    answer = state.get("answer", "")
    citations = state.get("citations", [])
    if not options["verify_citations"] or not answer:
        mark_used_citations(answer, citations)
        detail = (
            "citation verification is disabled"
            if not options["verify_citations"]
            else "no answer text to verify"
        )
        return {
            "steps": [
                *state.get("steps", []),
                WorkflowStep(name="verify", detail=detail, passages=len(citations)),
            ]
        }

    cleaned, dangling = checked_markers(answer, citations)
    return {
        "answer": cleaned,
        "steps": [
            *state.get("steps", []),
            WorkflowStep(
                name="verify",
                detail=(
                    f"dropped {len(dangling)} citation marker(s) with no matching passage"
                    if dangling
                    else f"verified citation markers across {len(citations)} evidence item(s)"
                ),
                passages=len(citations),
            ),
        ],
    }


def _novel_query(grade: dict, state: AgentState) -> bool:
    query = _query_key(grade.get("next_query") or "")
    return bool(query) and all(query != _query_key(q) for q in state.get("searched_queries", []))


def should_retry(state: AgentState, ctx: dict) -> str:
    options = resolve_options(state)
    if state.get("research_stop"):
        return "synthesize"
    if decided := decision_gates.route_after_grade(state, ctx, options):
        return decided
    grade = state.get("grade") or {}
    if options.get("combine_grade_and_answer") and (
        state.get("combined_error") or "combined_answer" in state
    ):
        graph_fallback = (
            _defer_graph_for_request(state, ctx, options)
            and not state.get("graph_fallback_done")
            and not state.get("combined_error")
        )
        if (
            not grade.get("sufficient")
            and (grade.get("next_queries") or graph_fallback)
            and int(state.get("round", 0)) < int(options["max_rounds"])
        ):
            return "plan"
        return "verify"
    if grade.get("stop") or grade.get("sufficient", True):
        return "synthesize"
    if options.get("staged_retrieval") and not state.get("fallback_done"):
        return "broaden"
    if state.get("round", 0) >= int(options["max_rounds"]):
        return "synthesize"
    return "plan" if _novel_query(grade, state) else "synthesize"


def route_after_classify(state: AgentState, ctx: dict) -> str:
    return "retrieve" if resolve_options(state).get("staged_retrieval") else "plan"


NODES = {
    "classify": classify_node,
    "plan": plan_node,
    "retrieve": retrieve_node,
    "broaden": broaden_node,
    "expand": expand_node,
    "grade": grade_node,
    "synthesize": synthesize_node,
    "verify": verify_node,
    "accept": decision_gates.accept_node,
}


_DEFAULT_GRAPH: Any = None


def warm() -> bool:
    try:
        build_graph(DEFAULTS)
    except ImportError:
        return False
    except Exception:  # pragma: no cover - warming must never break startup
        logger.debug("agentic warm-up failed", exc_info=True)
        return False
    return True


def build_graph(options: dict[str, Any], nodes: dict[str, Any] | None = None):
    global _DEFAULT_GRAPH
    if nodes is None and _DEFAULT_GRAPH is not None:
        return _DEFAULT_GRAPH

    from langgraph.graph import END, START, StateGraph

    is_default = nodes is None
    nodes = nodes or NODES
    builder = StateGraph(AgentState)
    for name in (
        "classify",
        "plan",
        "retrieve",
        "broaden",
        "expand",
        "grade",
        "synthesize",
        "verify",
        "accept",
    ):
        builder.add_node(
            name,
            _bind(nodes.get(name, NODES[name]), name),
        )
    builder.add_edge(START, "classify")
    builder.add_conditional_edges(
        "classify",
        _bind_router(route_after_classify),
        {"plan": "plan", "retrieve": "retrieve"},
    )
    builder.add_edge("plan", "retrieve")
    builder.add_edge("retrieve", "expand")
    builder.add_edge("expand", "grade")
    builder.add_conditional_edges(
        "grade",
        _bind_router(should_retry),
        {"broaden": "broaden", "plan": "plan", "synthesize": "synthesize", "verify": "verify"},
    )
    builder.add_edge("broaden", "expand")
    builder.add_edge("synthesize", "verify")
    builder.add_edge("verify", "accept")
    builder.add_conditional_edges(
        "accept",
        _bind_router(decision_gates.route_after_accept),
        {"synthesize": "synthesize", "end": END},
    )
    compiled = builder.compile()
    if is_default:
        _DEFAULT_GRAPH = compiled
    return compiled


SHOWS = ("retrieve", "broaden")


def _stage_of(name: str, state: dict) -> str:
    if name == "synthesize":
        return "rewrite" if state.get("repair_reason") else "write"
    if name == "accept":
        return "recheck" if int(state.get("repairs") or 0) else "check"
    return name


def _bind(fn, name: str = ""):
    def node(state, config):
        ctx = config["configurable"]["ctx"]
        before = len(state.get("steps") or [])
        started = time.perf_counter()
        with collect_token_usage() as usage, stage(_stage_of(name or fn.__name__, state)):
            result = fn(state, ctx)
        elapsed = time.perf_counter() - started
        request = ctx.get("request")
        if name in SHOWS and request is not None and isinstance(result, dict):
            request.show(result.get("passages") or [])
        if isinstance(result, dict):
            new_steps = (result.get("steps") or [])[before:]
            if new_steps:
                for step in new_steps[:-1]:
                    if step.duration_seconds is None:
                        step.duration_seconds = 0.0
                last = new_steps[-1]
                if last.duration_seconds is None:
                    last.duration_seconds = max(
                        0.0, elapsed - sum(step.duration_seconds or 0.0 for step in new_steps[:-1])
                    )
                last.input_tokens = usage.reported_input
                last.output_tokens = usage.reported_output
                last.cached_input_tokens = usage.reported_cached_input
                last.reasoning_tokens = usage.reported_reasoning
                last.provider_calls = usage.calls
                last.provider_retries = usage.retries
                last.model = usage.model
            for step in new_steps:
                if request is None:
                    continue
                request.report(step)
        return result

    node.__name__ = getattr(fn, "__name__", "node")
    return node


def _bind_router(fn):
    def router(state, config):
        return fn(state, config["configurable"]["ctx"])

    router.__name__ = getattr(fn, "__name__", "router")
    return router


class AgenticWorkflow:
    name = "agentic"
    intent: str | None = None

    def __init__(self, nodes: dict[str, Any] | None = None) -> None:
        self._nodes = nodes

    def run(self, request: WorkflowRequest, retriever: Any, llm: Any) -> WorkflowResult:
        requested = dict(request.options or {})
        options = {**DEFAULTS, **requested}
        if self.intent:
            options["intent"] = requested.get("intent") or self.intent
        options["min_context_passages"] = int(request.max_results)
        options["max_context_passages"] = max(
            int(options["max_context_passages"]), int(request.max_results)
        )
        overrides = options.get("nodes") or {}
        nodes = self._nodes or ({**NODES, **overrides} if overrides else None)

        try:
            graph = build_graph(options, nodes)
        except ImportError as exc:
            logger.warning("langgraph unavailable (%s); falling back to the simple workflow", exc)
            from pheasant.assistant.workflows.simple import SimpleWorkflow

            return SimpleWorkflow().run(request, retriever, llm)

        grader_model = options.get("grader_model")
        with_model = getattr(llm, "with_model", None)
        grader_llm = with_model(str(grader_model)) if grader_model and callable(with_model) else llm
        with_effort = getattr(grader_llm, "with_reasoning_effort", None)
        if callable(with_effort) and options.get("grader_reasoning_effort") is not None:
            grader_llm = with_effort(str(options["grader_reasoning_effort"]))
        planner_llm = llm
        with_effort = getattr(planner_llm, "with_reasoning_effort", None)
        if callable(with_effort) and options.get("planner_reasoning_effort") is not None:
            planner_llm = with_effort(str(options["planner_reasoning_effort"]))
        ctx = {
            "retriever": retriever,
            "llm": llm,
            "planner_llm": planner_llm,
            "grader_llm": grader_llm,
            "custom_nodes": bool(self._nodes or overrides),
            "request": request,
            "decider": decision_gates.for_request(request.decider, options),
        }
        initial: AgentState = {
            "question": request.question,
            "options": options,
            "explicit_options": list(requested),
            "passages": [],
            "round": 0,
            "plan_notes": [],
            "steps": [],
            "history": list(request.history or []),
            "search_question": request.search_question or "",
        }
        final = graph.invoke(
            initial,
            config={
                "configurable": {"ctx": ctx},
                "recursion_limit": 6 * max(1, deep.most_rounds(options)) + 12,
            },
        )

        citations = final.get("citations", [])
        depth = final.get("depth", "short")
        route = {
            "intent": final.get("intent", "knowledge"),
            "depth": depth,
            "why": {"depth": final.get("depth_why", "")},
            "decided_by": {"depth": final.get("depth_by", "rule")},
        }
        steps = deep.finish(final, route)
        return WorkflowResult(
            answer=final.get("answer", ""),
            citations=citations,
            retrieved_evidence_ids=list(
                dict.fromkeys(
                    str(p.chunk_id or p.node_id)
                    for p in final.get("passages", [])
                    if p.chunk_id or p.node_id
                )
            ),
            facts=final.get("facts", []),
            focus_node_ids=[c["node_id"] for c in citations if c.get("node_id")],
            mode=final.get("answer_mode", "extractive"),
            provider=llm.provider if llm else None,
            model=llm.model_id if llm else None,
            error=final.get("error"),
            search_mode="+".join(final.get("modes", [request.mode])),
            counts={
                "rounds": final.get("retrieval_rounds", final.get("round", 0)),
                "model_call_rounds": final.get("round", 0),
                "retrieval_rounds": final.get("retrieval_rounds", 0),
                "passages": len(final.get("passages", [])),
                "citations": len(citations),
                "insufficient_evidence": (final.get("grade") or {}).get("sufficient") is False,
                "intent": final.get("intent", "knowledge"),
                "depth": depth,
            },
            steps=steps,
            workflow=self.name,
            figures=final.get("figures", []),
            route=route,
            decisions=decision_gates.summary(final, ctx),
        )


class KnowledgeSummaryWorkflow(AgenticWorkflow):
    name = "knowledge-summary"
    intent = "knowledge"


def _describe(meta: dict | None) -> str:
    if not meta:
        return ""
    bits = [str(meta["type"])] if meta.get("type") else []
    if meta.get("language"):
        bits.append(str(meta["language"]))
    if meta.get("lines"):
        bits.append(f"{meta['lines']} lines")
    if meta.get("chunk_count"):
        bits.append(f"{meta['chunk_count']} chunk(s)")
    if meta.get("symbols"):
        bits.append("defines " + ", ".join(meta["symbols"]))
    return f"  ({' · '.join(bits)})" if bits else ""


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        key = _query_key(value)
        if key and key not in seen:
            seen.add(key)
            out.append(value.strip())
    return out


def _query_key(value: str) -> str:
    return " ".join(str(value).split()).casefold()


def _authorship_front_matter_first(question: str, passages: list) -> list:
    if not re.search(r"\b(author|authors|authored|wrote|written)\b", question, re.I):
        return passages
    ordered = list(passages)
    seen: set[str] = set()
    for index, passage in enumerate(ordered):
        node_id = str(getattr(passage, "node_id", "") or "")
        if not node_id or node_id in seen:
            continue
        seen.add(node_id)
        front_index = next(
            (
                later
                for later in range(index + 1, len(ordered))
                if getattr(ordered[later], "node_id", None) == node_id
                and str(getattr(ordered[later], "chunk_id", "") or "").endswith(":chunk=0000")
            ),
            None,
        )
        if front_index is not None:
            ordered[index], ordered[front_index] = ordered[front_index], ordered[index]
    return ordered


def _merge_passages(existing: list, incoming: list) -> list:
    merged = {p.key(): p for p in existing}
    for passage in incoming:
        current = merged.get(passage.key())
        if current is None:
            merged[passage.key()] = passage
        elif passage.score > current.score:
            media_hits.keep_matched(passage.raw, current.raw)
            merged[passage.key()] = passage
        else:
            media_hits.keep_matched(current.raw, passage.raw)
    return sorted(merged.values(), key=lambda p: -p.score)


def _parse_json(raw: str | None) -> dict | None:
    return json_object(raw)


def _why_not(llm: Any, raw: str | None) -> str:
    failure = getattr(llm, "last_failure", None)
    if failure:
        return short_reason(str(failure))
    return "reply was not JSON" if raw else "no reply"
