from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass, replace
from typing import Any

from pheasant.assistant import look_reader
from pheasant.assistant import manage_words as words
from pheasant.assistant import request_reader as reader
from pheasant.registry.kb_names import local_name
from pheasant.services import (
    ServiceContext,
    agent_lookups,
    agent_page,
    agent_settings,
    agent_timing,
    manage_hear,
    manage_more,
    virtual_kbs,
)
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


def writer(context: ServiceContext, effort: str | None = None) -> Any:
    from pheasant.assistant.llm import at_effort
    from pheasant.services import draft_checks

    llm = draft_checks.writer_model(context)
    if llm is None:
        return None
    llm, _ = at_effort(llm, effort or "low")
    return replace(llm, timeout=reader.READ_SECONDS)


_model = writer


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


def fits(page: Any) -> frozenset[str]:
    from pheasant.services import agent_actions

    areas = set(page.tab.areas) if page is not None else set()
    if not areas:
        return frozenset()
    every = agent_actions.every()
    return frozenset(name for name, one in every.items() if one.area in areas) | words.READS


class _Early:
    def __init__(self, told: Callable[[int, reader.Step], None]) -> None:
        self._told, self._known = told, {*reader.OPERATIONS, *manage_more.described()}
        self._lock = threading.Lock()
        self._written, self._said, self._open = "", 0, False

    def __call__(self, delta: str) -> None:
        with self._lock:
            self._written += delta
            self._tell()

    def restart(self) -> None:
        with self._lock:
            self._written, self._said = "", 0

    def open(self) -> None:
        with self._lock:
            self._open = True
            self._tell()

    def _tell(self) -> None:
        if not self._open:
            return
        for step in reader.begun(self._written, self._known)[self._said :]:
            self._said += 1
            self._told(self._said, step)


@dataclass(frozen=True)
class Asked:
    text: str
    recent: Sequence[Any]
    scope: Scope
    sure: bool = False
    effort: str | None = None
    web: bool = False
    page: Any = None
    on_step: Callable[[int, reader.Step], None] | None = None


def read(context: ServiceContext, asked: Asked) -> reader.Plan | None:
    text, recent = asked.text, asked.recent
    last = recent[-1] if recent else None
    sure = asked.sure or bool(isinstance(last, dict) and last.get("asked"))
    weighed = reader.Weighed(1.0)
    try:
        llm = _model(context, asked.effort)
        if llm is None:
            return _by_words(text)
        before = "\n\n".join(filter(None, (_before(recent), agent_page.told(asked.page))))

        def judge() -> reader.Weighed:
            with agent_timing.part(agent_timing.JUDGE):
                return reader.weigh(text, before, _decider(context, llm), manage_more.openers())

        plan = _planner(context, asked, before, llm)
        if sure or asked.on_step is None:
            weighed = weighed if sure else judge()
            if _only_asks(weighed):
                return reader.Plan(reader.QUESTION)
            early = _Early(asked.on_step) if asked.on_step is not None else None
            if early is not None:
                early.open()
            found = plan(early)
        else:
            weighed, found = _together(judge, plan, _Early(asked.on_step))
            if _only_asks(weighed):
                return reader.Plan(reader.QUESTION)
    except Exception:  # noqa: BLE001 - what cannot be read is answered as a question
        logger.warning("could not read a request with the model", exc_info=True)
        return _by_words(text)
    if found is None:
        logger.warning("the model gave no usable plan: %s", llm.last_failure or "unreadable reply")
        if weighed.change >= reader.CLEARLY:
            return reader.Plan(reader.UNREAD)
        return _by_words(text)
    return found


def _only_asks(weighed: reader.Weighed) -> bool:
    return weighed.change < reader.LIKELY and weighed.look < reader.LOOKS


def _planner(
    context: ServiceContext, asked: Asked, before: str, llm: Any
) -> Callable[[_Early | None], reader.Plan | None]:
    lookups = (agent_lookups.described(asked.web), agent_lookups.known(asked.web))
    extra = manage_more.described()
    first = fits(asked.page) if agent_settings.rules(context).tab_actions_first else frozenset()

    def plan(early: _Early | None) -> reader.Plan | None:
        with agent_timing.part(agent_timing.NAMES):
            names = _names(context, asked.scope)
        with agent_timing.part(agent_timing.PLAN):
            if first:
                found = reader.plan(asked.text, names, before, llm, extra, lookups, first, early)
                if found is not None and found.kind != reader.MORE:
                    return found
                if early is not None:
                    early.restart()
            return reader.plan(asked.text, names, before, llm, extra, lookups, on_text=early)

    return plan


def _together(
    judge: Callable[[], reader.Weighed],
    plan: Callable[[_Early | None], reader.Plan | None],
    early: _Early,
) -> tuple[reader.Weighed, reader.Plan | None]:
    pool = ThreadPoolExecutor(1, thread_name_prefix="pheasant-agent-plan")
    try:
        planned = pool.submit(copy_context().run, plan, early)
        weighed = judge()
        if _only_asks(weighed):
            return weighed, None
        early.open()
        return weighed, planned.result()
    finally:
        pool.shutdown(wait=False)
