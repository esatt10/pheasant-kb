from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.assistant import request_reader as reader
from pheasant.registry.kb_names import local_name
from pheasant.services import ServiceContext, manage_more, manage_talk

logger = logging.getLogger(__name__)
MOST_BASES = 60
MOST_SOURCES = 60
FEW_SOURCES = 12
MOST_BEFORE = 4
BEFORE_CHARS = 500


def _model(context: ServiceContext) -> Any:
    from pheasant.assistant.llm import at_effort
    from pheasant.services import draft_checks

    llm = draft_checks.writer_model(context)
    if llm is None:
        return None
    llm, _ = at_effort(llm, "low")
    return replace(llm, timeout=reader.READ_SECONDS)


def _decider(context: ServiceContext, llm: Any) -> Any:
    from pheasant.assistant import decisions
    from pheasant.connections import environment
    from pheasant.services import models

    settings = getattr(models.effective(context).config, "assistant", None)
    return decisions.resolve_decider(settings, llm, environment())


def _names(context: ServiceContext) -> str:
    here = context.knowledge_base(None)
    lines = ["KNOWLEDGE BASES (id | name | state | sources)"]
    bases = manage_talk._bases(context)
    bases.sort(key=lambda kb: kb["id"] != here)
    for kb in bases[:MOST_BASES]:
        held = [local_name(name) for name in manage_talk._sources(context, kb["id"])]
        most = MOST_SOURCES if kb["id"] == here else FEW_SOURCES
        more = f" and {len(held) - most} more" if len(held) > most else ""
        opened = " (open now)" if kb["id"] == here else ""
        lines.append(
            f"- {kb['id']}{opened} | {kb['name']} | {kb['lifecycle']} | "
            f"{', '.join(held[:most]) or 'none'}{more}"
        )
    return "\n".join(lines)


def _before(recent: Sequence[Any]) -> str:
    lines = []
    for turn in list(recent)[-MOST_BEFORE:]:
        if not isinstance(turn, dict):
            continue
        said = " ".join(str(turn.get("said") or "").split())[:BEFORE_CHARS]
        replied = " ".join(str(turn.get("replied") or "").split())[:BEFORE_CHARS]
        if said:
            lines += [f"Person: {said}", f"App: {replied}"]
    return "EARLIER IN THIS CHAT\n" + "\n".join(lines) if lines else ""


def read(
    context: ServiceContext, text: str, recent: Sequence[Any], sure: bool = False
) -> reader.Plan | None:
    last = recent[-1] if recent else None
    sure = sure or bool(isinstance(last, dict) and last.get("asked"))
    try:
        llm = _model(context)
        if llm is None:
            return None
        before = _before(recent)
        likely = 1.0 if sure else reader.likely(text, before, _decider(context, llm))
        if likely < reader.LIKELY:
            return reader.Plan(reader.QUESTION)
        found = reader.plan(text, _names(context), before, llm, manage_more.described())
    except Exception:  # noqa: BLE001 - what cannot be read is answered as a question
        logger.warning("could not read a request with the model", exc_info=True)
        return None
    if found is None:
        logger.warning("the model gave no usable plan: %s", llm.last_failure or "unreadable reply")
        return reader.Plan(reader.UNREAD) if likely >= reader.CLEARLY else None
    return found


def begin(context: ServiceContext, plan: reader.Plan) -> tuple[Any, tuple[reader.Step, ...]]:
    first, *rest = plan.steps
    made = {
        manage_talk._plain(str(step.values.get("name") or ""))
        for step in plan.steps
        if step.do in (words.CREATE, words.COPY, words.RENAME)
    }
    for step in rest:
        named = {manage_talk._plain(str(step.values.get(key) or "")) for key in ("kb", "origin")}
        if named & made or step.do == words.RESTORE:
            continue
        heard = manage_talk.settle(context, words.Managed(step.do, True, dict(step.values)))
        if heard is not None and heard.problem:
            return heard, ()
    return manage_talk.settle(context, words.Managed(first.do, True, dict(first.values))), tuple(
        rest
    )
