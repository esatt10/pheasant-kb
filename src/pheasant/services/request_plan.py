from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from pheasant.assistant import look_reader
from pheasant.assistant import manage_words as words
from pheasant.assistant import request_reader as reader
from pheasant.registry.kb_names import local_name
from pheasant.services import ServiceContext, agent_lookups, manage_hear, manage_more, virtual_kbs
from pheasant.services.agent_scope import Scope

logger = logging.getLogger(__name__)
MOST_BASES = 60
MOST_SOURCES = 60
FEW_SOURCES = 12
MOST_BEFORE = 4
BEFORE_CHARS = 500
_ONE = (
    "This chat works only in the open knowledge base. If the message names another one, or asks to "
    "make, copy, archive or list knowledge bases, still write the steps as said."
)
_ALL = (
    "No knowledge base is open. Fill kb with an id when the message names one or the earlier "
    "messages make it clear. Otherwise leave kb out; the app asks which one."
)


def _model(context: ServiceContext, effort: str | None = None) -> Any:
    from pheasant.assistant.llm import at_effort
    from pheasant.services import draft_checks

    llm = draft_checks.writer_model(context)
    if llm is None:
        return None
    llm, _ = at_effort(llm, effort or "low")
    return replace(llm, timeout=reader.READ_SECONDS)


def _decider(context: ServiceContext, llm: Any) -> Any:
    from pheasant.assistant import decisions
    from pheasant.connections import environment
    from pheasant.services import models

    settings = getattr(models.effective(context).config, "assistant", None)
    return decisions.resolve_decider(settings, llm, environment())


def _names(context: ServiceContext, scope: Scope) -> str:
    here = scope.here
    lines = [_ONE if not scope.wide else "" if here else _ALL]
    lines.append("KNOWLEDGE BASES (id | name | state | sources)")
    bases = manage_hear._bases(context)
    if not scope.wide:
        bases = [kb for kb in bases if kb["id"] == here]
    bases.sort(key=lambda kb: kb["id"] != here)
    for kb in bases[:MOST_BASES]:
        if kb["kind"] == virtual_kbs.KIND:
            opened = " (open now)" if kb["id"] == here else ""
            reads = virtual_kbs.listed(kb["origins"])
            lines.append(f"- {kb['id']}{opened} | {kb['name']} | virtual, reads {reads} | none")
            continue
        held = [local_name(name) for name in manage_hear._sources(context, kb["id"])]
        most = MOST_SOURCES if kb["id"] == here else FEW_SOURCES
        more = f" and {len(held) - most} more" if len(held) > most else ""
        opened = " (open now)" if kb["id"] == here else ""
        lines.append(
            f"- {kb['id']}{opened} | {kb['name']} | {kb['lifecycle']} | "
            f"{', '.join(held[:most]) or 'none'}{more}"
        )
    return "\n".join(lines).strip()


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


def _by_words(text: str) -> reader.Plan | None:
    looks = look_reader.by_words(text)
    return reader.Plan(reader.LOOK, looks=looks) if looks else None


def read(
    context: ServiceContext,
    text: str,
    recent: Sequence[Any],
    scope: Scope,
    sure: bool = False,
    effort: str | None = None,
    web: bool = False,
) -> reader.Plan | None:
    last = recent[-1] if recent else None
    sure = sure or bool(isinstance(last, dict) and last.get("asked"))
    try:
        llm = _model(context, effort)
        if llm is None:
            return _by_words(text)
        before = _before(recent)
        if sure:
            weighed = reader.Weighed(1.0)
        else:
            weighed = reader.weigh(text, before, _decider(context, llm), manage_more.openers())
        if weighed.change < reader.LIKELY and weighed.look < reader.LOOKS:
            return reader.Plan(reader.QUESTION)
        lookups = (agent_lookups.described(web), agent_lookups.known(web))
        found = reader.plan(
            text, _names(context, scope), before, llm, manage_more.described(), lookups
        )
    except Exception:  # noqa: BLE001 - what cannot be read is answered as a question
        logger.warning("could not read a request with the model", exc_info=True)
        return _by_words(text)
    if found is None:
        logger.warning("the model gave no usable plan: %s", llm.last_failure or "unreadable reply")
        if weighed.change >= reader.CLEARLY:
            return reader.Plan(reader.UNREAD)
        return _by_words(text)
    return found


def begin(
    context: ServiceContext, plan: reader.Plan, scope: Scope
) -> tuple[Any, tuple[reader.Step, ...]]:
    first, *rest = plan.steps
    made = {
        manage_hear._plain(str(step.values.get("name") or ""))
        for step in plan.steps
        if step.do in (words.CREATE, words.COPY, words.COMBINE, words.RENAME)
    }
    for step in rest:
        named = {manage_hear._plain(str(step.values.get(key) or "")) for key in ("kb", "origin")}
        if named & made or step.do == words.RESTORE:
            continue
        heard = manage_hear.settle(context, words.Managed(step.do, True, dict(step.values)), scope)
        if heard is not None and (heard.problem or heard.outside or heard.which):
            return heard, ()
    heard = manage_hear.settle(context, words.Managed(first.do, True, dict(first.values)), scope)
    return heard, tuple(rest)
