from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.assistant import request_reader as reader
from pheasant.persistence import schedules as store
from pheasant.security.authorization import PermissionDenied
from pheasant.services import (
    ServiceContext,
    agent_actions,
    agent_gate,
    agent_scope,
    agent_sessions,
    agent_settings,
    approvals,
    manage_hear,
    manage_talk,
    request_plan,
    workspace_agent,
)
from pheasant.services.errors import (
    InvalidRequest,
    SchedulesOnlyRead,
    ScheduleStepLimit,
    ServiceError,
)

DONE, ASKED, NOT_DONE, UNSURE = "done", "asked", "not_done", "unsure"
CHECKED, PARTLY, WAITING = "done_and_checked", "partly_done", "waiting_for_you"
TRIGGER, CHANNEL = "scheduled", "schedule"
ASKED_ALREADY = "It asked you about a delete less than a day ago, so it did not ask again."
UNSURE_SAYS = "It stopped in the middle of this, so I did not do it twice. Check it yourself."


def scope_of(context: ServiceContext) -> agent_scope.Scope:
    return agent_scope.resolve(context, agent_scope.WORKSPACE, context.knowledge_base())


def _settled(heard: manage_hear.Heard | None, said: str) -> dict[str, Any]:
    if heard is None:
        raise InvalidRequest(f"I could not tell what this names: {said}")
    if heard.which or heard.near:
        named = ", ".join((heard.which or heard.near)[:8])
        raise InvalidRequest(f"{said}: say which knowledge base ({named}).")
    if heard.problem or heard.action is None:
        raise InvalidRequest(heard.problem or f"I could not do: {said}")
    return manage_talk.checked(heard.action)


def understood(context: ServiceContext, task: str) -> list[dict[str, Any]]:
    scope = scope_of(context)
    if reader.simple(task):
        heard = manage_hear.hear(context, task, scope)
        if heard is not None:
            return [] if heard.managed.do in words.READS else [_settled(heard, task)]
    plan = request_plan.read(context, task, (), scope)
    if plan is None or plan.kind != reader.DO:
        return []
    first, rest = request_plan.begin(context, plan, scope)
    steps = [_settled(first, task)]
    for step in rest:
        heard = manage_hear.settle(context, words.Managed(step.do, True, dict(step.values)), scope)
        steps.append(_settled(heard, manage_talk.says(step)))
    return steps


def allowed(context: ServiceContext, steps: list[Any]) -> list[dict[str, Any]]:
    if not steps:
        return []
    rules = agent_settings.rules(context)
    if not rules.schedules_act:
        raise SchedulesOnlyRead()
    if len(steps) > rules.schedule_steps:
        raise ScheduleStepLimit(len(steps), rules.schedule_steps)
    kept = [manage_talk.checked(one) for one in steps]
    for one in kept:
        if one["do"] in words.READS:
            raise InvalidRequest("a schedule's steps change something; a look needs no step")
        known = agent_actions.require(one["do"])
        if not known.schedulable:
            raise InvalidRequest(f"This can't run by itself: {known.does}")
    return kept


def shown(context: ServiceContext, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    told = []
    for one in steps:
        level = agent_actions.of(one["do"]).level
        told.append(
            {
                "says": manage_talk.card(context, one).title,
                "level": level,
                "asks_first": level >= agent_actions.REACH,
                "undo": agent_actions.of(one["do"]).undo or None,
            }
        )
    return told


def alone(told: list[dict[str, Any]]) -> str:
    if not told:
        return "Read and write a result for you. It changes and sends nothing."
    asks = sum(1 for one in told if one["asks_first"])
    if not asks:
        return "The steps above, in this order. You can undo each one."
    if asks == len(told):
        return "Nothing. It asks you first each time."
    return "The steps that say so. It asks you first for the others."


def run(context: ServiceContext, work: Any, held: dict[str, Any], run_id: str) -> dict[str, Any]:
    try:
        workspace_agent.require_within(context, held["owner"], held["kb_id"], held["steps"])
    except ServiceError as exc:
        return {"did": [{"state": NOT_DONE, "says": str(exc)}], "outcome": NOT_DONE}
    session = agent_sessions.open_for(context, held["id"], agent_sessions.AGENT, CHANNEL)
    agent_sessions.titled(context, session["id"], f"Schedule: {held['task']}")
    told: list[dict[str, Any]] = []
    for number, action in enumerate(held["steps"]):
        before = store.begin_step(context.state, run_id, number)
        if before is not None:
            again = before if before.get("state") != "started" else _unsure(action)
            told.append(again)
            if again["state"] in (NOT_DONE, UNSURE):
                break
            continue
        try:
            work.check()
            done = _one(context, held, session, action)
        except (ServiceError, PermissionDenied) as exc:
            done = {"state": NOT_DONE, "says": f"{_named(action)}: {exc}", "do": action["do"]}
        store.end_step(context.state, run_id, number, done)
        told.append(done)
        if done["state"] == NOT_DONE:
            break
    return {"did": told, "outcome": outcome(told, len(held["steps"])), "session": session["id"]}


def outcome(told: list[dict[str, Any]], planned: int) -> str:
    states = [one["state"] for one in told]
    if states and all(state == NOT_DONE for state in states):
        return NOT_DONE
    if len(told) < planned or {NOT_DONE, UNSURE} & set(states):
        return PARTLY
    return WAITING if ASKED in states else CHECKED


def says(told: dict[str, Any]) -> str:
    return " ".join(str(one["says"]) for one in told["did"])


def _named(action: dict[str, Any]) -> str:
    values = {key: value for key, value in action.items() if key != "do"}
    return manage_talk.says(reader.Step(action["do"], values))


def _unsure(action: dict[str, Any]) -> dict[str, Any]:
    return {"state": UNSURE, "says": f"{_named(action)}: {UNSURE_SAYS}", "do": action["do"]}


def _one(
    context: ServiceContext, held: dict[str, Any], session: dict[str, Any], action: dict[str, Any]
) -> dict[str, Any]:
    who, action = str(session["principal"]), manage_talk.checked(action)
    level = agent_actions.of(action["do"]).level
    if level < agent_actions.REACH:
        press = manage_talk.Press(session["id"], who, CHANNEL, "saved", TRIGGER)
        done = manage_talk.act(context, action, press, manage_talk.card(context, action))
        return {"state": DONE, "says": done["says"], "step": done["step"], "do": action["do"]}
    if level == agent_actions.DELETE and _asked_lately(context, held):
        return {"state": ASKED, "says": ASKED_ALREADY, "do": action["do"]}
    given = {"level": agent_actions.PREPARE, "trigger": TRIGGER, "inputs": {"schedule": held["id"]}}
    with agent_gate.step(
        context, session["id"], who, agent_gate.ASK, action["do"], **given
    ) as step:
        card = manage_talk.part(context, action, scope_of(context), session=session["id"])
        step.result = {"approval": card["approval"], "shown": card["title"]}
    workspace_agent.tell(context, held["owner"], held["id"], workspace_agent.NEEDS_YES)
    return {
        "state": ASKED,
        "says": f"{card['title']}: this waits for your yes.",
        "approval": card["approval"],
        "link": approvals.link(context, card["approval"]),
        "do": action["do"],
    }


def _asked_lately(context: ServiceContext, held: dict[str, Any]) -> bool:
    hours = agent_settings.rules(context).schedule_delete_hours
    return store.asked_since(
        context.state, held["id"], datetime.now(UTC) - timedelta(hours=float(hours))
    )
