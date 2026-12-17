"""The agentic loop's judgements, asked through the Decisions API.

Measured on the lab region before this existed, 94% of an answer's time was
one model call (``grade_answer``, 6.0 s mean against 0.25 s of retrieval):
the combined path writes a whole answer in order to learn whether the
evidence was sufficient, and throws it away when it was not. The four gates
here take the *judgements* out of that call:

* **sufficiency** — a predicate over the evidence, plus a choice naming the
  kind of miss (content / location / file kind / absent). Nothing is written
  until the evidence is judged sufficient, so a thin round costs one
  decision (0.24 s p50) instead of one answer.
* **followup** — a choice among follow-up searches built from the evidence
  itself (the directories and symbols the hits carry, the question's own
  terms). The API writes nothing, so it can only *pick*; "none of these"
  ends replanning unless a different retrieval arm remains.
* **prune** — a relevance predicate per passage, asked in the same request,
  so the answer is written from what bears on the question rather than from
  every hit.
* **accept** — after the answer is written and its citations verified: is
  every claim supported by the passage it cites, and does it answer the
  question. Because a rejected draft is rewritten (at the assistant's own
  effort unless ``repair_efforts`` says otherwise), the first draft can be
  written at ``draft_reasoning_effort`` — cheap first, escalate on doubt.

Every judgement that cannot be had (no key, a refusal, a timeout, a circuit
opened by an earlier 401/404) falls back to the model-written path the loop
always had, and the step says so. ``shadow`` mode asks the same questions
beside that path and acts on none of them, recording only whether they
agreed — which is how a threshold is checked against reality before it is
trusted.
"""

from __future__ import annotations

import contextvars
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any, TypedDict

from pheasant.assistant import decisions
from pheasant.assistant.catalog import OPENAI_WIRE
from pheasant.assistant.decisions import Decider, DecisionUnavailable
from pheasant.assistant.workflows import WorkflowStep, drafting
from pheasant.assistant.workflows.decision_questions import (
    CRITERIA,
    GROUNDED,
    GROUNDED_COMPOSE,
    MISS_KINDS,
    RESPONSIVE,
    SETTLED,
    SUFFICIENCY,
    SUFFICIENCY_COMPOSE,
    UNCLEAR,
    followup_candidates,
)

#: How much of each cited document the acceptance gate reads. The writer read
#: whole documents (``chat.hydrate_citations``); a judge reading less would
#: call every claim drawn from past its cut unsupported — measured on the lab
#: region, a 4,000-character cut sent a correct answer to a rewrite.
ACCEPT_DOCUMENT_CHARS = 16_000
ACCEPT_TOTAL_CHARS = 120_000


def miss_of(choice: Any, sufficient: bool) -> str:
    """The miss kind to report: ``none`` when sufficient, ``unclear`` when the
    judgements disagree, otherwise the chosen kind."""

    if sufficient:
        return "none"
    kind = choice.choice if choice is not None and choice.choice in MISS_KINDS else "unclear"
    return "unclear" if kind == "none" else kind


def miss_description(kind: str) -> str:
    return UNCLEAR if kind == "unclear" else MISS_KINDS.get(kind, UNCLEAR)


def sufficiency_question(intent: str) -> str:
    """The sufficiency predicate's text for an intent (one spelling, two callers)."""

    if intent == "compose":
        return SUFFICIENCY_COMPOSE
    return SUFFICIENCY + CRITERIA.get(intent, "")


NONE_OF_THESE = "none"

_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="pheasant-decision")


class DecisionState(TypedDict, total=False):
    """The gates' half of the agent state (``AgentState`` inherits it).

    Declared rather than smuggled through other keys because LangGraph keeps
    only the keys its state schema names: a node returning one it does not
    know is a write that silently goes nowhere.
    """

    decided: bool
    decision_log: list[dict]
    relevance: dict[str, float]
    evidence_texts: dict[int, str]
    draft_effort: str | None
    acceptance: dict
    repair_reason: str
    repair_pending: bool
    repairs: int
    #: The evidence gap a written answer was left with, held for the
    #: acceptance gate to confirm or withdraw (``accept_node``).
    pending_gap: str


@dataclass
class GateOutcome:
    """What a gate did before the classic node ran (or instead of it)."""

    update: dict[str, Any] | None = None
    notes: list[WorkflowStep] = field(default_factory=list)
    shadow: Future | None = None


# ----------------------------------------------------------------- handles


def for_request(decider: Decider | None, options: dict[str, Any]) -> Decider | None:
    """Apply the per-request ``decisions`` / ``decision_gates`` options."""

    if decider is None:
        return None
    mode = str(options.get("decisions") or decider.mode).strip().lower()
    if mode not in decisions.MODES or mode == "off":
        return None
    gates = options.get("decision_gates")
    if isinstance(gates, (list, tuple)):
        decider = decider.with_gates(tuple(g for g in gates if g in decisions.GATES))
    return drafting.for_request(decider, options).with_mode(mode)


def active(ctx: dict, gate: str, mode: str = "beta") -> bool:
    """True when ``gate`` acts in this request and its endpoint is usable."""

    decider: Decider | None = ctx.get("decider")
    return bool(decider and decider.gate(gate, mode) and not decider.unavailable_reason)


def _log(state: dict, entry: dict[str, Any]) -> list[dict[str, Any]]:
    return [*(state.get("decision_log") or []), entry]


def _unavailable(gate: str, exc: Exception | str) -> tuple[str, dict[str, Any]]:
    reason = str(exc) or type(exc).__name__
    decisions.record(gate, "unavailable")
    return reason, {"gate": gate, "outcome": "unavailable", "reason": reason}


# ---------------------------------------------------------------- evidence


@dataclass
class Shown:
    """A passage as the gates read one: what a caller's own evidence becomes."""

    title: str
    snippet: str
    node_id: str | None = None
    relative_path: str | None = None


def evidence_input(
    question: str, intent: str, passages: list, shapes: dict, *, chars: int = 700
) -> str:
    """The shared evidence every sufficiency question reads.

    The same shape the model grader is given: numbered passages with file
    metadata and their preview text, and the result set's file types —
    because the *shape* of a result set is most of what a sufficiency
    judgement turns on, and a snippet alone does not show it.
    """

    from pheasant.assistant.workflows.agentic import _describe

    lines = [f"Question: {question}", f"Question type: {intent}", "", "Passages:"]
    for index, passage in enumerate(passages, start=1):
        lines.append(f"[{index}] {passage.title}{_describe(shapes.get(passage.node_id or ''))}")
        lines.append(" ".join(str(passage.snippet or "").split())[:chars])
        lines.append("")
    if shapes:
        kinds = sorted({str(meta.get("type") or "?") for meta in shapes.values()})
        lines.append(f"Result set: {len(passages)} passage(s); file types: {', '.join(kinds)}")
    return "\n".join(lines)


def _relevance_questions(count: int) -> list[dict[str, Any]]:
    return [
        decisions.predicate(
            f"relevant_{index}",
            f"Does passage [{index}] contain information a correct answer to the question "
            "would use?",
        )
        for index in range(1, count + 1)
    ]


# --------------------------------------------------------------- sufficiency


def grade(state: dict, ctx: dict, options: dict) -> GateOutcome:
    """Judge the evidence instead of (beta) or beside (shadow) the model grader."""

    decider: Decider | None = ctx.get("decider")
    if decider is None or "sufficiency" not in decider.gates or not options.get("grade_evidence"):
        return GateOutcome()
    passages = state.get("passages") or []
    if decider.mode == "shadow":
        if not passages or decider.unavailable_reason:
            return GateOutcome()
        context = contextvars.copy_context()
        return GateOutcome(
            shadow=_POOL.submit(context.run, _ask_sufficiency, state, ctx, options, False)
        )
    if decider.mode != "beta":
        return GateOutcome()
    round_index = int(state.get("round", 0)) + (0 if state.get("broadening_grade_pending") else 1)
    if decider.unavailable_reason:
        reason, entry = _unavailable("sufficiency", decider.unavailable_reason)
        return GateOutcome(
            notes=[_note(f"decisions unavailable ({reason}); grading with the model")]
        )
    if not passages:
        return GateOutcome(
            update=_decided(
                state,
                round_index,
                {"sufficient": False, "missing": "no matching passages", "next_queries": []},
                "no matching evidence to judge",
            )
        )
    if state.get("no_new_evidence") and state.get("round", 0) > 0:
        missing = str((state.get("grade") or {}).get("missing") or "the missing evidence")
        return GateOutcome(
            update=_decided(
                state,
                round_index,
                {"sufficient": False, "missing": missing, "next_queries": [], "stop": True},
                "stopped: the follow-up added no new evidence",
            )
        )
    try:
        judged = _ask_sufficiency(state, ctx, options, True)
    except DecisionUnavailable as exc:
        reason, entry = _unavailable("sufficiency", exc)
        return GateOutcome(
            notes=[_note(f"decisions unavailable ({reason}); grading with the model")]
        )
    update = _decided(state, round_index, judged["grade"], judged["detail"])
    update["relevance"] = {**(state.get("relevance") or {}), **judged["relevance"]}
    update["decision_log"] = [*update["decision_log"], *judged["log"]]
    update["steps"][-1].duration_seconds = judged["seconds"]
    return GateOutcome(update=update)


def _note(detail: str) -> WorkflowStep:
    return WorkflowStep(name="decide", detail=detail, duration_seconds=0.0)


def _decided(state: dict, round_index: int, grade: dict, detail: str) -> dict[str, Any]:
    grade = {**grade, "next_query": (grade.get("next_queries") or [""])[0]}
    return {
        "round": round_index,
        "broadening_grade_pending": False,
        "decided": True,
        "grade": grade,
        "decision_log": list(state.get("decision_log") or []),
        "steps": [
            *state.get("steps", []),
            WorkflowStep(name="decide", detail=detail, passages=len(state.get("passages") or [])),
        ],
    }


def _ask_sufficiency(state: dict, ctx: dict, options: dict, acting: bool) -> dict[str, Any]:
    """One Decisions request: sufficiency, miss kind, follow-up, relevance."""

    decider: Decider = ctx["decider"]
    retriever = ctx["retriever"]
    intent = str(state.get("intent") or "knowledge")
    window = state.get("passages", [])[: int(options["max_context_passages"])]
    shapes = retriever.metadata([p.node_id for p in window if p.node_id])
    round_index = int(state.get("round", 0)) + 1
    questions = [
        decisions.predicate("sufficient", sufficiency_question(intent)),
        decisions.choice(
            "miss",
            "What, if anything, is the main gap between the passages and what the question needs?",
            list(MISS_KINDS.items()),
        ),
    ]
    candidates: list[str] = []
    if decider.gate("followup", decider.mode) and round_index < int(options["max_rounds"]):
        candidates = followup_candidates(
            state["question"], intent, window, shapes, state.get("searched_queries") or []
        )
        if candidates:
            questions.append(
                decisions.choice(
                    "followup",
                    "If the passages are not enough, which search would most likely find what "
                    "is missing?",
                    [(query, f"Search for: {query}") for query in candidates]
                    + [(NONE_OF_THESE, "None of these searches targets the gap.")],
                )
            )
    relevance_window = window if decider.gate("prune", decider.mode) else []
    if len(relevance_window) > decider.prune_min_keep:
        questions += _relevance_questions(len(relevance_window))
    else:
        relevance_window = []
    result = decider.decide(evidence_input(state["question"], intent, window, shapes), questions)
    probability = result.probability("sufficient")
    if probability is None:
        raise DecisionUnavailable("the sufficiency question was refused")
    sufficient = probability >= decider.sufficient_threshold
    miss = result.choice("miss")
    miss_kind = miss_of(miss, sufficient)
    followup = result.choice("followup")
    chosen = (
        followup.choice if followup and followup.choice in candidates and not sufficient else ""
    )
    relevance = {
        passage.key(): result.probability(f"relevant_{index}")
        for index, passage in enumerate(relevance_window, start=1)
        if result.probability(f"relevant_{index}") is not None
    }
    outcome = "sufficient" if sufficient else "insufficient"
    if acting:
        decisions.record("sufficiency", outcome, result.seconds)
        if candidates and not sufficient:
            decisions.record("followup", "chosen" if chosen else "none")
    missing = "" if sufficient else miss_description(miss_kind)
    if sufficient:
        detail = f"evidence is sufficient (p={probability:.2f})"
    else:
        detail = f"missing: {miss_kind} (sufficiency p={probability:.2f})" + (
            f"; next: “{chosen}”" if chosen else "; no new query selected"
        )
    log = [
        {
            "gate": "sufficiency",
            "outcome": outcome,
            "probability": round(probability, 4),
            "threshold": decider.sufficient_threshold,
            "miss": miss_kind,
            "seconds": round(result.seconds, 3),
            "input_tokens": result.input_tokens,
            "round": round_index,
        }
    ]
    if candidates and not sufficient:
        log.append(
            {
                "gate": "followup",
                "outcome": "chosen" if chosen else "none",
                "candidates": candidates,
                "choice": followup.choice if followup else None,
                "confidence": followup.confidence if followup else None,
            }
        )
    return {
        "grade": {
            "sufficient": sufficient,
            "missing": missing,
            "next_queries": [chosen] if chosen else [],
            "miss": miss_kind,
            "probability": probability,
        },
        "relevance": relevance,
        "detail": detail,
        "log": log,
        "seconds": result.seconds,
    }


def after_classic(outcome: GateOutcome, state: dict, ctx: dict, result: dict) -> dict:
    """Merge a gate's notes and shadow judgement into the classic grade."""

    result = dict(result)
    result["decided"] = False
    if outcome.notes:
        before = len(state.get("steps") or [])
        steps = list(result.get("steps") or state.get("steps") or [])
        result["steps"] = steps[:before] + outcome.notes + steps[before:]
        result["decision_log"] = _log(
            state,
            {"gate": "sufficiency", "outcome": "unavailable", "detail": outcome.notes[0].detail},
        )
    if outcome.shadow is not None:
        decider: Decider = ctx["decider"]
        try:
            judged = outcome.shadow.result(timeout=decider.timeout + 1.0)
        except Exception as exc:  # noqa: BLE001 - a shadow never fails the answer
            _, entry = _unavailable("sufficiency", exc)
            result["decision_log"] = _log(state, {**entry, "mode": "shadow"})
            return result
        acted = bool((result.get("grade") or {}).get("sufficient", True))
        agree = acted == judged["grade"]["sufficient"]
        decisions.record_shadow("sufficiency", agree)
        result["decision_log"] = [
            *(state.get("decision_log") or []),
            *(
                {**entry, "mode": "shadow", "acted_on": acted, "agree": agree}
                for entry in judged["log"]
            ),
        ]
    return result


def route_after_grade(state: dict, ctx: dict, options: dict) -> str | None:
    """Where a decided round goes. ``None`` for a round the model graded."""

    if not state.get("decided"):
        return None
    from pheasant.assistant.workflows.agentic import _defer_graph_for_request

    grade = state.get("grade") or {}
    if grade.get("sufficient") or grade.get("stop"):
        return "synthesize"
    if int(state.get("round", 0)) >= int(options["max_rounds"]):
        return "synthesize"
    if _defer_graph_for_request(state, ctx, options) and not state.get("graph_fallback_done"):
        return "plan"
    if options.get("staged_retrieval") and not state.get("fallback_done"):
        return "broaden"
    from pheasant.assistant.workflows.agentic import _query_key

    searched = {_query_key(q) for q in state.get("searched_queries", [])}
    novel = any(
        _query_key(q) and _query_key(q) not in searched for q in grade.get("next_queries") or []
    )
    return "plan" if novel else "synthesize"


# ---------------------------------------------------------------- synthesis


@dataclass
class Draft:
    """How ``synthesize_node`` writes this answer."""

    passages: list
    llm: Any
    system_suffix: str = ""
    on_delta: Any = None
    effort: str | None = None
    steps: list[WorkflowStep] = field(default_factory=list)


def prepare_synthesis(state: dict, ctx: dict, options: dict, passages: list) -> Draft:
    """Cap and prune the passages, and pick the draft's effort and stream."""

    llm = ctx.get("llm")
    passages = drafting.window(passages, options)
    draft = Draft(passages=passages, llm=llm)
    decider: Decider | None = ctx.get("decider")
    if decider is None or decider.mode != "beta":
        return draft
    relevance = state.get("relevance") or {}
    repairing = bool(state.get("repair_reason"))
    if "prune" in decider.gates and relevance and len(passages) > decider.prune_min_keep:
        kept = [p for p in passages if relevance.get(p.key(), 1.0) >= decider.relevant_threshold]
        if len(kept) < decider.prune_min_keep:
            ranked = sorted(passages, key=lambda p: -float(relevance.get(p.key(), 1.0)))
            chosen = {p.key() for p in ranked[: decider.prune_min_keep]}
            kept = [p for p in passages if p.key() in chosen]
        # A rewrite reads the same cut as the draft it replaces, so the two
        # cite the same numbered passages; it is counted and shown once.
        draft.passages = kept
        dropped = len(passages) - len(kept)
        if not repairing:
            decisions.record("prune", "pruned" if dropped else "kept")
        if dropped and not repairing:
            draft.steps.append(
                WorkflowStep(
                    name="prune",
                    detail=f"left out {dropped} of {len(passages)} passage(s) judged irrelevant "
                    f"(p < {decider.relevant_threshold:g})",
                    passages=len(kept),
                    duration_seconds=0.0,
                )
            )
    if repairing:
        draft.system_suffix = (
            "\n\nREVISION: a reviewer judged an earlier draft of this answer "
            f"{state['repair_reason']}. Write it again so that every claim is stated by the "
            "passage it cites, and answer the question that was asked."
        )
    long_answer = str(state.get("depth") or "short") == "long"
    # An artifact is never drafted cheap: a low-effort first draft is a bet that
    # a short answer comes out right, and an artifact is not rewritten by this
    # gate at all (compose_review checks it), so nothing would catch the miss.
    artifact = state.get("intent") == "compose"
    if repairing:
        draft.llm, draft.effort = drafting.repair_llm(llm, decider, int(state["repairs"]))
    elif not long_answer and not artifact and active(ctx, "accept"):
        draft.llm, draft.effort = drafting.at_effort(llm, decider.draft_reasoning_effort)
    request = ctx.get("request")
    if (
        not repairing
        and not long_answer
        and state.get("decided")
        and request is not None
        and getattr(request, "on_draft", None) is not None
        and getattr(llm, "provider", None) in OPENAI_WIRE
    ):
        from pheasant.assistant.streaming import TextPreview

        draft.on_delta = TextPreview(request.on_draft)
    return draft


def finish_synthesis(
    state: dict, ctx: dict, answer: str, citations: list[dict], documents: dict, draft: Draft
) -> dict[str, Any]:
    """The evidence the acceptance gate reads, and an evidence-gap note."""

    out: dict[str, Any] = {"pending_gap": ""}
    grade = state.get("grade") or {}
    artifact = state.get("intent") == "compose"
    # An artifact ends with its own list of what the passages did not document
    # (chat.COMPOSE_SYSTEM); a generic gap line under it repeats that list less
    # precisely, and reads as a judgement on the artifact.
    if (
        state.get("decided")
        and grade.get("sufficient") is False
        and not artifact
        and "Evidence gap:" not in answer
    ):
        gap = grade.get("missing") or "the available passages are incomplete"
        # The gap was judged on previews before anything was written. When the
        # acceptance gate will read the finished answer, it decides whether the
        # answer left the gap open (``SETTLED``), and the line waits for it.
        if answer and citations and active(ctx, "accept"):
            out["pending_gap"] = gap
        else:
            answer = with_gap(answer, gap)
    out["answer"] = answer
    if ctx.get("decider") is not None and "accept" in ctx["decider"].gates:
        texts: dict[int, str] = {}
        # The judge reads what the writer read. An artifact draws on many more
        # documents than a short answer, and a judge cut off before the last of
        # them calls every component taken from those unsupported.
        whole = sum(len(doc.text or "") for doc in documents.values()) if artifact else 0
        budget = max(ACCEPT_TOTAL_CHARS, whole)
        for citation in citations:
            index = citation["index"]
            text = documents[index].text if index in documents else ""
            per_document = len(text or "") if artifact else ACCEPT_DOCUMENT_CHARS
            text = (text or str(citation.get("snippet") or ""))[
                : min(max(per_document, ACCEPT_DOCUMENT_CHARS), budget)
            ]
            budget -= len(text)
            texts[int(index)] = text
        out["evidence_texts"] = texts
    out["draft_effort"] = draft.effort
    return out


# ---------------------------------------------------------------- acceptance


def with_gap(answer: str, gap: str) -> str:
    return f"{answer}\n\nEvidence gap: {gap}" if answer else f"Evidence gap: {gap}"


def accept_node(state: dict, ctx: dict) -> dict:
    """Judge the finished answer, then settle any evidence gap it was left with.

    A gap ``finish_synthesis`` held back is added unless the judge found that
    the answer settles the question (``SETTLED`` at ``accept_threshold``).
    Every path that did not ask (a refusal, an unavailable endpoint) adds it,
    as before; a rewrite re-derives it from its own draft.
    """

    # Consume the previous rewrite request even when the writer returned
    # extracts and the judge skips them. Only this judgement can request another.
    update = {"repair_pending": False, **_judge_answer(state, ctx)}
    settled = update.pop("_settled", None)
    gap = str(state.get("pending_gap") or "")
    if not gap or update.get("repair_pending"):
        return update
    decider: Decider | None = ctx.get("decider")
    threshold = decider.accept_threshold if decider is not None else 1.0
    accepted = (update.get("acceptance") or {}).get("accepted") is True
    cited = any(c.get("used") and c.get("index") is not None for c in state.get("citations") or [])
    if (
        accepted
        and cited
        and not state.get("refusal")
        and settled is not None
        and settled >= threshold
    ):
        decisions.record("gap", "withdrawn")
        steps = list(update.get("steps") or [])
        if steps and steps[-1].name == "accept":
            steps[-1] = replace(
                steps[-1],
                detail=f"{steps[-1].detail}; evidence gap withdrawn, the answer settles the "
                f"question (settled p={settled:.2f})",
            )
            update["steps"] = steps
        # The earlier grade only saw previews. Keep its trace, but pass the final
        # judgement to the public counts and web fallback policy.
        grade = {**(state.get("grade") or {}), "sufficient": True, "missing": ""}
        return {**update, "pending_gap": "", "grade": grade}
    decisions.record("gap", "kept")
    return {**update, "answer": with_gap(str(state.get("answer") or ""), gap), "pending_gap": ""}


def _judge_answer(state: dict, ctx: dict) -> dict:
    """Judge the finished answer; ask for one rewrite when it is rejected."""

    decider: Decider | None = ctx.get("decider")
    if decider is None or "accept" not in decider.gates or decider.mode not in ("beta", "shadow"):
        return {}
    answer = str(state.get("answer") or "")
    citations = state.get("citations") or []
    if state.get("answer_mode") != "llm" or not answer or not citations:
        return {}
    shadow = decider.mode == "shadow"
    if decider.unavailable_reason:
        reason, entry = _unavailable("accept", decider.unavailable_reason)
        if shadow:
            return {"decision_log": _log(state, {**entry, "mode": "shadow"})}
        return _accept_step(state, f"decisions unavailable ({reason}); answer not judged", entry)
    texts = state.get("evidence_texts") or {}
    used = [c for c in citations if c.get("used")] or citations
    lines = [f"QUESTION: {state['question']}", "", "ANSWER:", answer, "", "PASSAGES:"]
    headers = [f"[{citation['index']}] {citation.get('title') or ''}" for citation in used]
    passages = [
        texts.get(int(citation["index"])) or str(citation.get("snippet") or "") for citation in used
    ]
    # Fitted to the judge's context: sent whole, an artifact's 57 documents
    # were a 422 on every call and the gate judged nothing.
    # Everything sent but the passages, separators included (two per passage).
    fitted = decider.fit("\n".join(lines + headers) + "\n\n" * len(headers), passages)
    if fitted is None:
        reason = f"the answer alone is longer than the judge's {decider.context_tokens:,} tokens"
        entry = {"gate": "accept", "outcome": "skipped", "reason": reason}
        if shadow:
            return {"decision_log": _log(state, {**entry, "mode": "shadow"})}
        return _accept_step(state, f"answer not judged ({reason})", entry)
    for header, text in zip(headers, fitted, strict=True):
        lines += [header, text, ""]
    trimmed = sum(len(text) for text in passages) - sum(len(text) for text in fitted)
    questions = [
        decisions.predicate(
            "grounded",
            GROUNDED + (GROUNDED_COMPOSE if state.get("intent") == "compose" else ""),
        ),
        decisions.predicate("responsive", RESPONSIVE),
    ]
    gap = str(state.get("pending_gap") or "")
    if gap:
        questions.append(decisions.predicate("settled", SETTLED))
    try:
        result = decider.decide("\n".join(lines), questions)
    except DecisionUnavailable as exc:
        reason, entry = _unavailable("accept", exc)
        if shadow:
            return {"decision_log": _log(state, {**entry, "mode": "shadow"})}
        return _accept_step(state, f"decisions unavailable ({reason}); answer not judged", entry)
    grounded, responsive = result.probability("grounded"), result.probability("responsive")
    if grounded is None or responsive is None:
        reason, entry = _unavailable("accept", "the acceptance questions were refused")
        if shadow:
            return {"decision_log": _log(state, {**entry, "mode": "shadow"})}
        return _accept_step(state, f"decisions unavailable ({reason}); answer not judged", entry)
    threshold = decider.accept_threshold
    accepted = grounded >= threshold and responsive >= threshold
    repairs = int(state.get("repairs") or 0)
    settled = result.probability("settled") if gap else None
    entry = {
        "gate": "accept",
        "grounded": round(grounded, 4),
        "responsive": round(responsive, 4),
        **({"settled": round(settled, 4), "gap": gap} if settled is not None else {}),
        "threshold": threshold,
        "seconds": round(result.seconds, 3),
        "input_tokens": result.input_tokens,
        "repairs": repairs,
        "draft_effort": state.get("draft_effort"),
        **({"passages_cut_chars": trimmed} if trimmed else {}),
    }
    scores = f"grounded p={grounded:.2f}, responsive p={responsive:.2f}"
    if trimmed:
        # A judge reading less than the writer read underrates grounding; say so.
        scores += f"; passages cut by {trimmed:,} characters to fit the judge"
    if shadow:
        decisions.record_shadow("accept", accepted)
        return {
            "decision_log": _log(
                state,
                {**entry, "outcome": "accepted" if accepted else "rejected", "mode": "shadow"},
            )
        }
    acceptance = {"accepted": accepted, "grounded": grounded, "responsive": responsive}
    if accepted:
        decisions.record("accept", "accepted", result.seconds)
        return {
            **_accept_step(state, f"answer accepted ({scores})", {**entry, "outcome": "accepted"}),
            "acceptance": acceptance,
            "_settled": settled,
        }
    artifact = state.get("intent") == "compose"
    can_repair = (
        repairs < decider.max_repairs
        and ctx.get("llm") is not None
        and str(state.get("depth") or "short") != "long"
        # The acceptance thresholds were calibrated on short answers, and on an
        # artifact neither score is evidence yet: grounded p=0.01 on
        # configurations `terraform validate` accepts, and a responsive miss
        # whose rewrite dropped two of the components asked for. An artifact
        # is checked by compose_review instead; these scores are reported.
        and not artifact
    )
    if can_repair:
        problems = []
        if grounded < threshold:
            problems.append("to make claims its cited passages do not state")
        if responsive < threshold:
            problems.append("not to answer the question that was asked")
        decisions.record("accept", "repaired", result.seconds)
        _, rewrite_effort = drafting.repair_llm(ctx.get("llm"), decider, repairs + 1)
        return {
            **_accept_step(
                state,
                f"draft rejected ({scores}); rewriting at {rewrite_effort or 'full'} effort",
                {**entry, "outcome": "repaired"},
            ),
            "acceptance": acceptance,
            "repair_reason": " and ".join(problems),
            "repair_pending": True,
            "repairs": repairs + 1,
        }
    decisions.record("accept", "rejected", result.seconds)
    return {
        **_accept_step(
            state,
            f"artifact judged ({scores}); returned as written, the scores are reported "
            "for artifacts rather than acted on"
            if artifact
            else f"answer rejected ({scores}); returned as written",
            {**entry, "outcome": "rejected"},
        ),
        "acceptance": acceptance,
        "_settled": settled,
    }


def _accept_step(state: dict, detail: str, entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "decision_log": _log(state, entry),
        "steps": [
            *state.get("steps", []),
            WorkflowStep(
                name="accept",
                detail=detail,
                passages=len(state.get("citations") or []),
                duration_seconds=entry.get("seconds"),
            ),
        ],
    }


def route_after_accept(state: dict, ctx: dict) -> str:
    return "synthesize" if state.get("repair_pending") else "end"


def summary(final: dict, ctx: dict) -> dict[str, Any]:
    """The ``decisions`` block of the answer payload; empty when none ran."""

    decider: Decider | None = ctx.get("decider")
    if decider is None:
        return {}
    acceptance = final.get("acceptance") or {}
    return {
        **decider.describe(),
        "available": decider.unavailable_reason is None,
        **(
            {"unavailable_reason": decider.unavailable_reason} if decider.unavailable_reason else {}
        ),
        "calls": list(final.get("decision_log") or []),
        "accepted": acceptance.get("accepted"),
        "repairs": int(final.get("repairs") or 0),
        "draft_effort_used": final.get("draft_effort"),
    }
