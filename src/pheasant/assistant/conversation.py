from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any

from pheasant.assistant.markup import outside_code

MAX_HISTORY_TURNS = 6
MAX_ANSWER_CHARS = 1200
MAX_HISTORY_ITEMS = 50
CARRIED_WEIGHT = 0.5


class HistoryError(ValueError): ...


@dataclass(frozen=True)
class Turn:
    question: str
    answer: str = ""


_MARKER_RE = re.compile(r"\s?\[(?:\d{1,2}|fig:\d{1,2})\]")


def normalize_history(raw: Any) -> list[Turn]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise HistoryError("history must be a list of {question, answer} turns")
    if len(raw) > MAX_HISTORY_ITEMS:
        raise HistoryError(
            f"history holds at most {MAX_HISTORY_ITEMS} turns; send the most recent ones"
        )
    turns: list[Turn] = []
    for index, item in enumerate(raw):
        if isinstance(item, Turn):
            turns.append(item)
            continue
        if not isinstance(item, dict):
            raise HistoryError(f"history[{index}] must be an object with a question")
        question = item.get("question")
        if not isinstance(question, str) or not question.strip():
            raise HistoryError(f"history[{index}] needs a non-empty question")
        answer = item.get("answer") or ""
        if not isinstance(answer, str):
            raise HistoryError(f"history[{index}].answer must be text")
        turns.append(Turn(question=question.strip(), answer=_clean_answer(answer)))
    return turns[-MAX_HISTORY_TURNS:]


def _clean_answer(answer: str) -> str:
    text = outside_code(answer, lambda prose: _MARKER_RE.sub("", prose)).strip()
    if len(text) > MAX_ANSWER_CHARS:
        text = text[:MAX_ANSWER_CHARS].rstrip() + "…"
    return text


_FOLLOW_UP_PATTERNS = (
    r"^(?:and|also|so|but|then|or)\b",
    r"^(?:what|how) about\b",
    r"^why(?: not| is that| does it)?\??$",
    r"\b(?:tell me more|go on|continue|elaborate|expand on (?:that|this|it)|more detail)\b",
    r"\b(?:it|its|they|them|their|this|that|these|those)\b",
    r"\bthe (?:first|second|third|last|former|latter|same|above|previous|other) (?:one|option|"
    r"step|point|part|file|approach)s?\b",
)
_FOLLOW_UP_RE = re.compile("|".join(_FOLLOW_UP_PATTERNS))


def follow_up_reason(question: str, history: list[Turn]) -> str | None:
    if not history:
        return None
    text = " ".join((question or "").lower().split())
    if not text:
        return None
    if len(text.split()) <= 4:
        return "short question after an earlier turn"
    match = _FOLLOW_UP_RE.search(text)
    if match:
        return f"refers back (“{match.group(0).strip()}”)"
    return None


REWRITE_SYSTEM = """You rewrite a follow-up question into a standalone search \
question for a knowledge base. Use the conversation to replace pronouns and \
references ("it", "the second one", "that approach") with what they refer to. \
Keep the user's intent and wording otherwise. Reply with the rewritten \
question only — no quotes, no preamble."""


def standalone_question(
    question: str, history: list[Turn], llm: Any = None
) -> tuple[str, str | None]:
    reason = follow_up_reason(question, history)
    if reason is None:
        return question, None
    previous = history[-1]
    if llm is not None:
        rewritten = llm.try_complete(
            REWRITE_SYSTEM,
            f"{history_block(history)}\nFollow-up question: {question}",
            max_output_tokens=120,
        )
        rewritten = " ".join(str(rewritten or "").split()).strip("\"' ")
        if rewritten and len(rewritten) <= 400:
            return rewritten, f"{reason}; rewritten as “{rewritten}”"
        failure = getattr(llm, "last_failure", None) or (
            "reply too long" if rewritten else "no reply"
        )
        joined = f"{previous.question} {question}"
        return joined, (
            f"{reason}; model rewrite unavailable ({str(failure).splitlines()[0][:80]}); "
            "searched together with the previous question"
        )
    joined = f"{previous.question} {question}"
    return joined, f"{reason}; searched together with the previous question"


def carried_question(history: list[Turn]) -> str | None:
    return history[-1].question if history else None


def history_block(history: list[Turn]) -> str:
    if not history:
        return ""
    lines = ["Earlier in this conversation (context only — cite the passages, not this):"]
    for turn in history:
        lines.append(f"Q: {turn.question}")
        if turn.answer:
            lines.append(f"A: {turn.answer}")
    lines.append("")
    return "\n".join(lines)


def carry(found: list[Any], carried: list[Any]) -> list[Any]:
    merged = {passage.key(): passage for passage in found}
    for passage in carried:
        if passage.key() in merged:
            continue
        merged[passage.key()] = replace(
            passage, score=passage.score * CARRIED_WEIGHT, mode="carried"
        )
    return sorted(merged.values(), key=lambda p: (-p.score, p.key()))
