from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from typing import Any

from pheasant.assistant import look_reader, request_reader
from pheasant.services import (
    agent_gate,
    agent_look,
    agent_scope,
    agent_sessions,
    agent_timing,
    agent_web,
    request_plan,
    session_settings,
)


def open_session(talk: Any) -> None:
    say, context = talk.say, talk.context
    place = agent_sessions.AGENT if talk.scope.wide else agent_sessions.ASK
    held = agent_sessions.open_for(context, say.conversation, place, say.channel, say.principal)
    if say.settings:
        agent_sessions.change_settings(context, held["id"], say.settings, place, say.channel)
        held = agent_sessions.mine(context, held["id"], say.principal)
    told = session_settings.effective(context, held["settings"])
    talk.session = held["id"]
    talk.settings = {name: one["value"] for name, one in told.items()}
    talk.chosen = session_settings.chosen(context, held["settings"])
    talk.scope = agent_scope.within(talk.scope, talk.settings.get("knowledge_bases") or ())


def recorded(talk: Any, text: str) -> Any:
    if not text:
        return nullcontext()
    return _asked(talk, text)


@contextmanager
def _asked(talk: Any, text: str) -> Iterator[agent_gate.Step]:
    here = talk.scope.here
    changed = {
        name: talk.chosen[name]
        for name in ("web", "model", "decision_model", "reasoning", "as_of")
        if talk.chosen.get(name)
    }
    agent_sessions.titled(talk.context, str(talk.session), text)
    with agent_gate.step(
        talk.context,
        str(talk.session),
        talk.who,
        agent_gate.ASK,
        "ask",
        kb_id=here,
        inputs={"settings": changed, "by_agent": talk.say.by_agent},
        said=text,
    ) as step:
        step.bases = () if here else talk.scope.bases
        yield step


def look(talk: Any, looks: tuple[look_reader.Look, ...], text: str) -> request_reader.Plan | None:
    web = talk.web(text)
    seen = _see(talk, looks, text, web)
    if web.pages:
        return _after_web(talk, seen, text, web)
    return seen.plan if seen.plan is not None else _told(talk, seen)


def _see(
    talk: Any, looks: tuple[look_reader.Look, ...], text: str, web: agent_web.Web
) -> agent_look.Seen:
    say = talk.say
    with agent_timing.part(agent_timing.LOOK):
        return agent_look.see(
            talk.thinks,
            text,
            say.recent,
            talk.scope,
            looks,
            principal=say.principal,
            web=web,
            track=talk.looking,
            effort=talk.effort,
        )


def _told(talk: Any, seen: agent_look.Seen) -> None:
    talk.text(seen.text)


def search(talk: Any, text: str) -> request_reader.Plan | None:
    web = talk.web(text)
    if problem := web.why_not():
        talk.text(problem, "problem")
        return None
    asked = request_plan.Asked(
        text, talk.say.recent, talk.scope, True, talk.effort, True, talk.page
    )
    plan = request_plan.read(talk.thinks, asked)
    looks = plan.looks if plan is not None and plan.kind == request_reader.LOOK else ()
    if not any(look.get == agent_web.LOOKUP for look in looks):
        looks = (look_reader.Look(agent_web.LOOKUP, {"query": agent_web.subject(text)}), *looks)
    return _after_web(talk, _see(talk, looks, text, web), text, web)


def _after_web(
    talk: Any, seen: agent_look.Seen, text: str, web: agent_web.Web
) -> request_reader.Plan | None:
    steps = web.steps(seen.plan.steps) if seen.plan is not None else ()
    if not steps and agent_web.adds(text):
        steps = web.best()
    if not steps:
        if seen.plan is not None:
            agent_web.require_known(steps)
        return _told(talk, seen)
    pages = len(web.pages)
    talk.text(f"I searched the internet and read {pages} {'page' if pages == 1 else 'pages'}.")
    return request_reader.Plan(request_reader.DO, tuple(steps))
