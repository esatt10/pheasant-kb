from __future__ import annotations

import contextvars
import copy
import threading
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any

from pheasant.assistant import decisions
from pheasant.assistant.decisions import DecisionUnavailable
from pheasant.assistant.providers import TokenUsage, absorb_token_usage, collect_token_usage
from pheasant.assistant.streaming import TextPreview
from pheasant.assistant.workflows import WorkflowStep, decision_gates
from pheasant.assistant.workflows.evidence import checked_markers
from pheasant.stage_clock import stage

IN_EVERY_DRAFT = 3
FEWEST_TO_SPLIT = 6

Write = Callable[[list[dict], Any], str]


@dataclass
class Written:
    place: int
    text: str
    finished: dict[str, Any]
    usage: TokenUsage
    seconds: float
    asked: Any = None
    report: dict[str, Any] = field(default_factory=dict)

    def accepted(self) -> bool:
        return self.report.get("accepted") is True

    def standing(self) -> tuple[bool, int, float, int]:
        scores = [self.report.get("grounded"), self.report.get("responsive")]
        known = [float(one) for one in scores if one is not None]
        return (
            bool(self.report),
            -len(self.report.get("unsupported") or []),
            min(known) if len(known) == 2 else 0.0,
            -self.place,
        )


class OneVoice:
    def __init__(self, emit: Callable[[str], None]) -> None:
        self._emit = emit
        self._lock = threading.Lock()
        self._speaker: int | None = None
        self._settled = False

    def preview(self, place: int) -> TextPreview:
        def say(text: str) -> None:
            with self._lock:
                if self._speaker is None:
                    self._speaker = place
                if self._settled or self._speaker != place:
                    return
                self._emit(text)

        return TextPreview(say)

    def settle(self) -> None:
        with self._lock:
            self._settled = True


def wanted(state: dict, ctx: dict, citations: list[dict]) -> bool:
    decider = ctx.get("decider")
    return bool(
        citations
        and decider is not None
        and decider.drafts > 1
        and decision_gates.active(ctx, "accept")
        and not state.get("repair_reason")
        and str(state.get("depth") or "short") == "short"
        and state.get("intent") != "compose"
    )


def shares(citations: list[dict], count: int, passages: str) -> list[list[dict]]:
    if passages != "split" or len(citations) < FEWEST_TO_SPLIT:
        return [list(citations) for _ in range(count)]
    rest = citations[IN_EVERY_DRAFT:]
    return [[*citations[:IN_EVERY_DRAFT], *rest[place::count]] for place in range(count)]


def _one(
    place: int,
    state: dict,
    ctx: dict,
    shown: list[dict],
    documents: dict,
    draft: decision_gates.Draft,
    write: Write,
    on_delta: Any,
) -> Written:
    started = time.perf_counter()
    with collect_token_usage() as usage:
        with stage("draft"):
            text = write(shown, on_delta)
        own = [copy.copy(one) for one in shown]
        text, _ = checked_markers(text, own)
        finished = decision_gates.finish_synthesis(state, ctx, text, own, documents, draft)
        made = Written(place, text, finished, usage, 0.0)
        decider = ctx["decider"]
        judged = {**state, **finished, "citations": own}
        try:
            with stage("draft_check"):
                made.asked = decision_gates.ask_acceptance(judged, decider)
        except DecisionUnavailable:
            made.asked = None
        if made.asked is not None:
            made.report = decision_gates.acceptance_report(
                decider, made.asked.result, made.asked.questions
            )
    made.seconds = time.perf_counter() - started
    return made


def write(
    state: dict,
    ctx: dict,
    citations: list[dict],
    documents: dict,
    draft: decision_gates.Draft,
    produce: Write,
) -> tuple[dict[str, Any], WorkflowStep]:
    decider = ctx["decider"]
    split = shares(citations, decider.drafts, decider.draft_passages)
    voice = OneVoice(ctx["request"].on_draft) if draft.on_delta else None
    pool = ThreadPoolExecutor(max_workers=len(split), thread_name_prefix="pheasant-draft")
    made: list[Written] = []
    failed: list[BaseException] = []
    try:
        open_: set[Future] = {
            pool.submit(
                contextvars.copy_context().run,
                _one,
                place,
                state,
                ctx,
                shown,
                documents,
                draft,
                produce,
                voice.preview(place) if voice else None,
            )
            for place, shown in enumerate(split)
        }
        while open_ and not any(one.accepted() for one in made):
            done, open_ = wait(open_, return_when=FIRST_COMPLETED)
            for future in done:
                error = future.exception()
                if error is None:
                    made.append(future.result())
                else:
                    failed.append(error)
    finally:
        if voice:
            voice.settle()
        pool.shutdown(wait=False, cancel_futures=True)
    if not made:
        raise failed[0]
    for one in made:
        absorb_token_usage(one.usage)
    won = max(made, key=lambda one: (one.accepted(), *one.standing()))
    decisions.record("drafts", "accepted" if won.accepted() else "none_accepted")
    entry = {
        "gate": "drafts",
        "outcome": "accepted" if won.accepted() else "none_accepted",
        "chosen": won.place + 1,
        "drafts": len(split),
        "passages": decider.draft_passages,
        "still_writing": len(open_),
        "failed": len(failed),
        "seconds": [round(one.seconds, 3) for one in sorted(made, key=lambda one: one.place)],
    }
    why = "the first one accepted" if won.accepted() else "the better of them"
    detail = f"wrote {len(split)} drafts side by side and kept draft {won.place + 1}, {why}"
    if open_:
        detail += "; the other was still being written, so its tokens are not in this step"
    if failed:
        detail += f"; {len(failed)} failed"
    return (
        {
            **won.finished,
            "judged": {"answer": won.finished["answer"], "asked": won.asked},
            "decision_log": [*(state.get("decision_log") or []), entry],
        },
        WorkflowStep(name="synthesize", detail=detail, passages=len(citations)),
    )
