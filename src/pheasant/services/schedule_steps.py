from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.assistant import request_reader as reader
from pheasant.persistence import schedules as store
from pheasant.persistence import step_lists
from pheasant.services import (
    ServiceContext,
    agent_actions,
    agent_scope,
    agent_sessions,
    agent_settings,
    approvals,
    manage_hear,
    manage_talk,
    request_plan,
    step_cards,
    step_runner,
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
WAIT_SECONDS = 300.0
ASKED_ALREADY = "It asked you about a delete less than a day ago, so it did not ask again."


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
    steps = []
    for step in plan.steps:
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
    list_id = f"ls_{run_id}"
    if step_lists.by_id(context.state, list_id) is None:
        lately = _asked_lately(context, held)
        steps = [
            reader.Step(one["do"], _values(one), settled=True)
            for one in held["steps"]
            if not (lately and agent_actions.of(one["do"]).level == agent_actions.DELETE)
        ]
        if not steps:
            told = [{"state": ASKED, "says": ASKED_ALREADY, "do": held["steps"][0]["do"]}]
            return {"did": told, "outcome": WAITING, "session": session["id"]}
        step_cards.prepare(
            context,
            steps,
            scope_of(context),
            session["id"],
            named=held["task"][:80],
            trigger=TRIGGER,
            list_id=list_id,
        )
        step_runner.press_quietly(context, list_id, "saved", CHANNEL)
    else:
        step_runner.advance(context, list_id, here=True)
    _wait(context, work, list_id)
    told = _all_told(context, held, list_id)
    if any(one["state"] == ASKED and one.get("approval") for one in told):
        workspace_agent.tell(context, held["owner"], held["id"], workspace_agent.NEEDS_YES)
    result = {"did": told, "outcome": outcome(told, len(held["steps"])), "session": session["id"]}
    return {**result, "list": list_id}


def _wait(context: ServiceContext, work: Any, list_id: str) -> None:
    until = time.monotonic() + WAIT_SECONDS
    while True:
        rows = step_lists.steps(context.state, list_id)
        busy = any(one["state"] in (step_lists.RUNNING, step_lists.FOLLOWING) for one in rows)
        next_up = any(one["state"] == step_lists.READY and one["pressed"] for one in rows)
        if not (busy and next_up) or time.monotonic() >= until:
            return
        work.check()
        time.sleep(1.0)
        step_runner.advance(context, list_id, here=True)


def _all_told(context: ServiceContext, held: dict[str, Any], list_id: str) -> list[dict[str, Any]]:
    left = step_cards.told_rows(context, list_id)
    told = []
    for action in held["steps"]:
        if not left or left[0]["do"] != action["do"]:
            told.append({"state": ASKED, "says": ASKED_ALREADY, "do": action["do"]})
            continue
        found = _told(context, list_id, left.pop(0))
        if found is not None:
            told.append(found)
    return told


def _told(context: ServiceContext, list_id: str, one: dict[str, Any]) -> dict[str, Any] | None:
    state, do = one["state"], one["do"]
    if state in (step_lists.DONE, step_lists.FOLLOWING):
        return {"state": DONE, "says": one["says"], "step": one["step"], "do": do}
    if state == step_lists.UNSURE:
        return {"state": UNSURE, "says": f"{one['title']}: {step_cards.UNSURE_SAYS}", "do": do}
    if state in (step_lists.FAILED, step_lists.REFUSED, step_lists.UNCLEAR):
        why = one["error"] or one.get("problem")
        return {"state": NOT_DONE, "says": f"{one['title']}: {why}", "do": do}
    if state == step_lists.READY and not one["pressed"]:
        held = step_lists.by_id(context.state, list_id) or {}
        approval = held.get("approval_id")
        return {
            "state": ASKED,
            "says": f"{one['title']}: this waits for your yes.",
            "approval": approval,
            "link": approvals.link(context, str(approval)),
            "do": do,
        }
    return None


def outcome(told: list[dict[str, Any]], planned: int) -> str:
    states = [one["state"] for one in told]
    if states and all(state == NOT_DONE for state in states):
        return NOT_DONE
    if len(told) < planned or {NOT_DONE, UNSURE} & set(states):
        return PARTLY
    return WAITING if ASKED in states else CHECKED


def says(told: dict[str, Any]) -> str:
    return " ".join(str(one["says"]) for one in told["did"])


def _values(action: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in action.items() if key != "do"}


def _asked_lately(context: ServiceContext, held: dict[str, Any]) -> bool:
    hours = agent_settings.rules(context).schedule_delete_hours
    return store.asked_since(
        context.state, held["id"], datetime.now(UTC) - timedelta(hours=float(hours))
    )
