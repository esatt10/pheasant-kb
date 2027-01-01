from __future__ import annotations

from dataclasses import replace
from typing import Any

from pheasant.assistant.decisions import Decider
from pheasant.assistant.llm import at_effort
from pheasant.config.assistant_decisions import DRAFT_PASSAGES, MAX_DRAFTS, REPAIR_EFFORTS

MAX_REQUEST_REPAIRS = 3
BRIEF = (
    "\n\nLENGTH: answer in the first sentence, then add only what the question needs, in at most "
    "120 words. Keep every name, number, default and condition the question asks about, each "
    "with its citation. Do not restate the question, add background or summarize."
)


def window(passages: list, options: dict[str, Any]) -> list:
    cap = options.get("synthesis_passages")
    if isinstance(cap, int) and not isinstance(cap, bool) and cap > 0:
        return passages[:cap]
    return passages


def _drafts_for(decider: Decider, options: dict[str, Any]) -> Decider:
    drafts, passages, brief = decider.drafts, decider.draft_passages, decider.brief_drafts
    requested = options.get("drafts")
    if isinstance(requested, int) and not isinstance(requested, bool):
        if 1 <= requested <= MAX_DRAFTS:
            drafts = requested
    if options.get("draft_passages") in DRAFT_PASSAGES:
        passages = str(options["draft_passages"])
    if isinstance(options.get("brief_drafts"), bool):
        brief = options["brief_drafts"]
    return replace(decider, drafts=drafts, draft_passages=passages, brief_drafts=brief)


def for_request(decider: Decider, options: dict[str, Any]) -> Decider:
    decider = _drafts_for(decider, options)
    max_repairs, efforts = decider.max_repairs, decider.repair_efforts
    requested = options.get("max_repairs")
    if isinstance(requested, int) and not isinstance(requested, bool):
        if 0 <= requested <= MAX_REQUEST_REPAIRS:
            max_repairs = requested
    ladder = options.get("repair_efforts")
    ladder = [ladder] if isinstance(ladder, str) else ladder
    if isinstance(ladder, (list, tuple)) and all(e in REPAIR_EFFORTS for e in ladder):
        efforts = tuple(ladder)
    if (max_repairs, efforts) == (decider.max_repairs, decider.repair_efforts):
        return decider
    return decider.with_repairs(max_repairs, efforts)


def repair_llm(llm: Any, decider: Decider, attempt: int) -> tuple[Any, str | None]:
    effort = decider.repair_effort(attempt)
    return at_effort(llm, None if effort == "full" else effort)
