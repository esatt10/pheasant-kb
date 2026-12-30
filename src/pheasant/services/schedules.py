from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.assistant import schedule_words
from pheasant.persistence import run_store
from pheasant.persistence import schedules as store
from pheasant.registry.kb_names import local_name
from pheasant.schedule_rule import (
    EVENT,
    BadRule,
    Rule,
    a_month,
    from_dict,
    next_after,
    sentence,
    upcoming,
)
from pheasant.security.authorization import require_permission
from pheasant.services import (
    ServiceContext,
    acting,
    agent_settings,
    approvals,
    audit,
    schedule_places,
    schedule_steps,
    schedule_wakes,
    workspace_agent,
)
from pheasant.services.errors import (
    AgentsNotReady,
    InvalidRequest,
    PersonNeeded,
    ScheduleChanged,
    ScheduleLimit,
    ScheduleNotFound,
)

MAX_TASK = 2_000
ASK_AFTER = 5
WHY_PAUSED = {
    "failures": "It failed three times in a row. Read the last error, change it, then resume.",
    "access_lost": "You lost access to what it reads. Resume it once you have access again.",
    "by_you": "You paused it.",
    "nobody_answers": "No Admin answers for it any more. An Admin saves it again to keep it.",
    "ended": "It reached its last day. Renew it to keep it.",
}


@dataclass(frozen=True)
class Ask:
    text: str = ""
    task: str | None = None
    rule: dict[str, Any] | None = None
    tz: str = "UTC"
    sources: tuple[str, ...] = ()
    place: str | None = None
    confirm: str | None = None
    agent: str = ""
    knowledge_base: str | None = None
    principal: str | None = None
    steps: tuple[dict[str, Any], ...] | None = None
    workspace: bool = False
    page: Any = None


@dataclass(frozen=True)
class Understood:
    task: str
    rule: Rule
    picked: bool
    place: dict[str, Any] = field(default_factory=dict)
    sources: tuple[str, ...] = ()
    problem: str = ""
    steps: tuple[dict[str, Any], ...] = ()


def _require_on(context: ServiceContext) -> None:
    if not context.config.agents.schedules_enabled:
        raise AgentsNotReady("scheduled tasks are off in this install (agents.schedules_enabled)")


def _writer(context: ServiceContext) -> Any:
    from pheasant.services import draft_checks

    return draft_checks.writer_model(context)


def _who(context: ServiceContext, principal: str | None, workspace: bool) -> str:
    return workspace_agent.require_admin(context) if workspace else acting.person(principal)


def _read(context: ServiceContext, ask: Ask, who: str) -> tuple[Understood, dict[str, Any]]:
    with workspace_agent.as_agent(context, who):
        found = understand(context, ask, who)
        reached = schedule_steps.acts(context, list(found.steps))
        workspace_agent.require_within(context, who, context.knowledge_base(), reached)
        return found, card(context, found, who)


def _signed(context: ServiceContext, who: str) -> dict[str, Any]:
    kept = acting.sign_in(context)
    return {"made_by": kept} if workspace_agent.is_agent(who) else kept


def _most(context: ServiceContext, who: str) -> int:
    rules = agent_settings.rules(context)
    if workspace_agent.is_agent(who):
        return rules.schedules_per_workspace
    return rules.schedules_per_person


def understand(context: ServiceContext, ask: Ask, who: str) -> Understood:
    now = datetime.now(UTC)
    try:
        if ask.rule:
            rule = from_dict({"tz": ask.tz, **ask.rule})
            task, picked, wanted = str(ask.task or ask.text), False, ask.place or ""
        else:
            text = str(ask.text or "").strip()
            Rule("day", tz=ask.tz)
            found = schedule_words.read(text, ask.tz, now)
            if found is None and text and (llm := _writer(context)) is not None:
                found = schedule_words.read_with_model(text, ask.tz, now, llm)
            if found is None:
                raise InvalidRequest(
                    "say when to do this, for example: every weekday at 8, tell me what changed"
                )
            rule, picked = found.rule, found.picked
            task, wanted = str(ask.task or found.task), ask.place or found.place
    except BadRule as exc:
        raise InvalidRequest(str(exc)) from exc
    task = " ".join(task.split())
    if not task:
        raise InvalidRequest("say what to do each time")
    if len(task) > MAX_TASK:
        raise InvalidRequest(f"keep the task under {MAX_TASK} characters")
    rule = schedule_wakes.about(context, rule)
    if rule.every != EVENT and next_after(rule, now) is None:
        raise InvalidRequest("that time has passed; pick a later one")
    place = schedule_places.find(context, who, wanted) if wanted else None
    problem = ""
    if wanted and place is None:
        problem = f"I cannot reach {wanted}, so the result comes to you instead."
    steps = (
        ask.steps if ask.steps is not None else schedule_steps.understood(context, task, ask.page)
    )
    kept = tuple(schedule_steps.allowed(context, list(steps)))
    return Understood(
        task, rule, picked, place or {}, _sources(context, ask.sources), problem, kept
    )


def _sources(context: ServiceContext, names: tuple[str, ...]) -> tuple[str, ...]:
    from pheasant.services import kb_scope

    kb_id = context.knowledge_base()
    return tuple(kb_scope.require_source(context, kb_id, name) for name in dict.fromkeys(names))


def _digest(context: ServiceContext, found: Understood, who: str) -> str:
    said = json.dumps(
        [
            context.knowledge_base(),
            found.task,
            found.rule.as_dict(),
            list(found.sources),
            found.place.get("id"),
            list(found.steps),
            workspace_agent.is_agent(who),
        ],
        sort_keys=True,
    )
    return hashlib.sha256(said.encode()).hexdigest()


def card(context: ServiceContext, found: Understood, who: str = "") -> dict[str, Any]:
    rules = agent_settings.rules(context)
    monthly = a_month(found.rule)
    times = "once" if found.rule.every == "once" else f"about {monthly:g} times a month"
    if found.rule.every == EVENT:
        times = "each time it happens"
    does = schedule_steps.shown(context, list(found.steps))
    cost = f"At most ${rules.scheduled_run_limit:.2f} a run, {times}"
    posting = None
    if found.place:
        people = found.place.get("people")
        reach = f"reaches {people} people" if people else "reaches everyone in it"
        posting = {
            "place": found.place["label"],
            "says": f"{found.place['label']} ({reach}). It asks you each time.",
        }
    return {
        "task": found.task,
        "rule": found.rule.as_dict(),
        "when": sentence(found.rule),
        "hour_picked": found.picked,
        "next": [due.isoformat() for due in upcoming(found.rule, datetime.now(UTC))],
        "looks_at": [local_name(name) for name in found.sources],
        "looks_at_says": ", ".join(local_name(name) for name in found.sources)
        or "Everything you can open in this knowledge base",
        "if_nothing_changed": "It does the steps each time."
        if does
        else "It says so quietly and uses no AI model.",
        "steps": list(found.steps),
        "does": does,
        "may_do_alone": schedule_steps.alone(does),
        "ends": _ends(context),
        "posting": posting,
        "cost": f"No AI model runs it, {times}" if does else cost,
        "problem": found.problem or None,
        "confirm": _digest(context, found, who),
        "runs_as": workspace_agent.name(context, who),
    }


def _ends(context: ServiceContext) -> str:
    days = float(agent_settings.rules(context).schedule_days)
    return store.stamp(datetime.now(UTC) + timedelta(days=days))


def create(context: ServiceContext, ask: Ask) -> dict[str, Any]:
    require_permission("knowledge.use")
    _require_on(context)
    who = _who(context, ask.principal, ask.workspace)
    found, shown = _read(context, ask, who)
    if ask.confirm is None:
        return {"saved": False, "card": shown}
    if ask.confirm != shown["confirm"]:
        raise ScheduleChanged("the task is not the one on the card; read the new card first")
    kb_id = context.knowledge_base()
    proposed = bool(ask.agent)
    if proposed:
        _require_room(context, who)
    schedule_id = _placed(
        context,
        lambda most: store.add(
            context.state,
            {
                "kb_id": kb_id,
                "owner": who,
                "task": found.task,
                "rule": found.rule.as_dict(),
                "sources": list(found.sources),
                "place": found.place,
                "state": store.PROPOSED if proposed else store.ACTIVE,
                "made_by": ask.agent[:80] or "person",
                "next_at": _next(found.rule),
                "steps": list(found.steps),
                "ends_at": _ends(context),
                "identity": {} if proposed else _signed(context, who),
            },
            None if proposed else most,
        ),
        who,
    )
    if not proposed:
        _remember(context, who)
        _trigger(context, schedule_id, who)
    _audit(
        context, "schedule.proposed" if proposed else "schedule.created", schedule_id, found.task
    )
    return {"saved": True, "schedule": get(context, schedule_id, principal=who)}


def _next(rule: Rule) -> str | None:
    after = next_after(rule, datetime.now(UTC))
    return store.stamp(after) if after else None


def _require_room(context: ServiceContext, who: str) -> None:
    held, most = store.counted(context.state, who), _most(context, who)
    if held >= most:
        raise ScheduleLimit(held, most)


def _remember(context: ServiceContext, who: str) -> None:
    if not workspace_agent.is_agent(who):
        acting.remember(context, who)


def _placed(context: ServiceContext, save: Callable[[int], Any], who: str) -> Any:
    try:
        return save(_most(context, who))
    except store.TooMany as full:
        raise ScheduleLimit(full.held, full.most) from full


def trigger_id(schedule_id: str) -> str:
    return f"schedule:{schedule_id}"


def _trigger(context: ServiceContext, schedule_id: str, who: str) -> None:
    kb_id = context.config.knowledge_base_id
    run_store.add_trigger(context.state, kb_id, trigger_id(schedule_id), "schedule", who)
    run_store.set_trigger(context.state, trigger_id(schedule_id), run_store.ACTIVE)


def _audit(context: ServiceContext, action: str, schedule_id: str, task: str) -> None:
    audit.record(
        context.state,
        action,
        "schedule",
        schedule_id,
        knowledge_base=context.knowledge_base(),
        details={"task": task[:200]},
    )


def _load(context: ServiceContext, schedule_id: str, who: str) -> dict[str, Any]:
    kb_id = context.knowledge_base()
    held = store.one(context.state, schedule_id, who, kb_id)
    if held is None and workspace_agent.may_manage(context):
        held = store.one(context.state, schedule_id, workspace_agent.principal(context), kb_id)
    if held is None:
        raise ScheduleNotFound(schedule_id)
    return held


def shape(held: dict[str, Any], last: dict[str, Any] | None = None) -> dict[str, Any]:
    rule, active = from_dict(held["rule"]), held["state"] == store.ACTIVE
    return {
        "id": held["id"],
        "version": int(held["version"]),
        "task": held["task"],
        "when": sentence(rule),
        "rule": rule.as_dict(),
        "sources": [local_name(name) for name in held["sources"]],
        "place": held["place"].get("label"),
        "steps": held["steps"],
        "ends": held["ends_at"],
        "state": held["state"],
        "why_paused": WHY_PAUSED.get(str(held["pause_reason"]), held["pause_reason"]),
        "made_by": held["made_by"],
        "next": held["next_at"] if active else None,
        "unopened": int(held["unopened"]),
        "ask_to_keep": active and held["asked_at"] == "now",
        "last_run": shape_run(last, short=True) if last else None,
        "created_at": held["created_at"],
    }


def shape_run(run: dict[str, Any], short: bool = False) -> dict[str, Any]:
    result = run["result"]
    found = {
        "id": run["id"],
        "due_at": run["due_at"],
        "state": run["state"],
        "late": bool(run["late"]),
        "by_hand": bool(run["by_hand"]),
        "finished_at": run["finished_at"],
        "opened": run["opened_at"] is not None,
        "error": run["error"],
    }
    if short:
        return found
    return {
        **found,
        "answer": result.get("answer"),
        "citations": result.get("citations") or [],
        "changed": result.get("changed") or {},
        "did": result.get("did") or [],
        "outcome": result.get("outcome"),
        "session": result.get("session"),
        "started_by": run["woken"].get("count") or None,
        "post": result.get("post"),
    }


def listing(
    context: ServiceContext,
    principal: str | None = None,
    knowledge_base: str | None = None,
    workspace: bool = False,
) -> dict[str, Any]:
    from pheasant.services import kb_scope

    require_permission("knowledge.use")
    if workspace:
        require_permission(workspace_agent.SECURITY)
    who = workspace_agent.principal(context) if workspace else acting.person(principal)
    with kb_scope.bound(context.knowledge_base(knowledge_base)):
        held = store.of_owner(context.state, who, context.knowledge_base())
        last = store.last_runs(context.state, [item["id"] for item in held])
        mode = run_store.switch(context.state, context.config.knowledge_base_id)
        posts = store.waiting_posts(context.state, who, context.knowledge_base())
        return {
            "available": bool(context.config.agents.schedules_enabled),
            "mode": mode["mode"],
            "paused_for_everyone": bool(mode.get("paused")),
            "used": store.counted(context.state, who),
            "most": _most(context, who),
            "may_act": agent_settings.rules(context).schedules_act,
            "schedules": [
                {**shape(item, last.get(item["id"])), "post_waiting": posts.get(item["id"])}
                for item in held
            ],
            "places": [] if workspace else schedule_places.listed(context, who),
            "ready_made": ready_made(),
        }


def ready_made() -> list[dict[str, str]]:
    from pheasant.extensions import installed_extensions

    return [
        {"title": task.title, "ask": task.ask, "about": task.about, "from": extension.id}
        for extension in installed_extensions()
        for task in extension.ready_tasks
    ]


def get(
    context: ServiceContext, schedule_id: str, *, principal: str | None = None
) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = _load(context, schedule_id, acting.person(principal))
    last = store.last_runs(context.state, [schedule_id]).get(schedule_id)
    return shape(held, last)


def results(
    context: ServiceContext,
    schedule_id: str,
    *,
    principal: str | None = None,
    limit: int = 20,
    opened: bool = True,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = _load(context, schedule_id, acting.person(principal))
    found = store.runs(context.state, schedule_id, max(1, min(int(limit), 100)))
    if opened:
        with context.state.conn:
            context.state.conn.execute(
                "UPDATE schedule_runs SET opened_at=? WHERE schedule_id=? AND opened_at IS NULL "
                "AND state='done'",
                (store.stamp(), schedule_id),
            )
            context.state.conn.execute(
                "UPDATE schedules SET unopened=0, "
                "asked_at=CASE WHEN asked_at='now' THEN 'answered' ELSE asked_at END WHERE id=?",
                (schedule_id,),
            )
    return {"schedule": shape(held), "results": [shape_run(run) for run in found]}


def update(
    context: ServiceContext,
    schedule_id: str,
    version: int,
    *,
    action: str = "",
    ask: Ask | None = None,
    principal: str | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    _require_on(context)
    held = _load(context, schedule_id, acting.person(principal))
    who = str(held["owner"])
    if int(held["version"]) != int(version):
        raise ScheduleChanged("this task has changed since you opened it; read it again first")
    values: dict[str, Any] = {}
    if ask is not None:
        found, shown = _read(context, ask, who)
        if ask.confirm is None:
            return {"saved": False, "card": shown}
        if ask.confirm != shown["confirm"]:
            raise ScheduleChanged("the task is not the one on the card; read the new card first")
        values = {
            "task": found.task,
            "rule": found.rule.as_dict(),
            "sources": list(found.sources),
            "place": found.place,
            "fingerprint": "",
            "steps": list(found.steps),
            "ends_at": _ends(context),
            "woken": {},
        }
        if held["state"] == store.FINISHED:
            values["state"] = store.ACTIVE
    if action in ("resume", "approve", "renew", "keep"):
        reached = schedule_steps.acts(context, held["steps"])
        workspace_agent.require_within(context, who, held["kb_id"], reached)
    if action == "pause":
        values.update(state=store.PAUSED, pause_reason="by_you")
    elif action in ("resume", "approve"):
        if held["state"] == store.PROPOSED and action != "approve":
            raise InvalidRequest("an agent proposed this task; approve it first")
        if held["state"] == store.PROPOSED and not approvals.by_a_person():
            raise PersonNeeded(approvals.page(context, "/schedules"))
        values.update(state=store.ACTIVE, pause_reason=None, unopened=0)
    elif action == "renew":
        values.update(state=store.ACTIVE, pause_reason=None, ends_at=_ends(context))
    elif action == "keep":
        values.update(unopened=0, asked_at="answered")
    elif action:
        raise InvalidRequest("action must be pause, resume, approve, renew or keep")
    if not values:
        raise InvalidRequest("nothing to change")
    if values.get("state") == store.ACTIVE or ask is not None:
        rule = from_dict(values.get("rule") or held["rule"])
        values["next_at"] = _next(rule)
        if values["next_at"] is None and rule.every != EVENT:
            raise InvalidRequest("that time has passed; pick a later one")
    if ask is not None or action in ("resume", "approve", "renew"):
        values["identity"] = _signed(context, who)
    adds = held["state"] not in store.COUNTED_STATES
    if not _placed(
        context,
        lambda most: store.change(
            context.state, schedule_id, version, values, owner=who, most=most if adds else None
        ),
        who,
    ):
        raise ScheduleChanged("this task has changed since you opened it; read it again first")
    _remember(context, who)
    if values.get("state") == store.ACTIVE:
        _trigger(context, schedule_id, who)
    elif values.get("state") == store.PAUSED:
        run_store.set_trigger(context.state, trigger_id(schedule_id), run_store.PAUSED, "by you")
    _audit(context, f"schedule.{action or 'changed'}", schedule_id, str(held["task"]))
    return {"saved": True, "schedule": get(context, schedule_id, principal=who)}


def run_now(
    context: ServiceContext, schedule_id: str, *, principal: str | None = None
) -> dict[str, Any]:
    require_permission("knowledge.use")
    _require_on(context)
    held = _load(context, schedule_id, acting.person(principal))
    who = str(held["owner"])
    if held["state"] == store.PROPOSED:
        raise InvalidRequest("an agent proposed this task; approve it first")
    if held["state"] == store.PAUSED:
        raise InvalidRequest("this task is paused; resume it first")
    mode = run_store.switch(context.state, context.config.knowledge_base_id)
    if mode["mode"] != run_store.RUNNING or mode.get("paused"):
        raise AgentsNotReady("work that runs by itself is not running yet in this install")
    _remember(context, who)
    _trigger(context, schedule_id, who)
    run = store.start_run(context.state, held, datetime.now(UTC), by_hand=True)
    if run is None:
        raise InvalidRequest("a run of this task is still going")
    return {"run": run, "state": store.WAITING}


def delete(
    context: ServiceContext, schedule_id: str, *, principal: str | None = None
) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = _load(context, schedule_id, acting.person(principal))
    run_store.set_trigger(context.state, trigger_id(schedule_id), run_store.PAUSED, "deleted")
    store.remove(context.state, schedule_id)
    _audit(context, "schedule.deleted", schedule_id, str(held["task"]))
    return {"deleted": schedule_id}


def try_it(context: ServiceContext, ask: Ask) -> dict[str, Any]:
    from pheasant.services import assistant

    require_permission("knowledge.use")
    _require_on(context)
    task = " ".join(str(ask.task or ask.text).split())
    if not task:
        raise InvalidRequest("say what to do each time")
    request = assistant.AnswerRequest(
        question=task,
        principal=ask.principal,
        source_names=list(_sources(context, ask.sources)) or None,
        save=False,
        visual="none",
    )
    found = assistant.answer(context, request)
    return {"answer": found.get("answer"), "citations": found.get("citations") or []}


def asks(text: str) -> bool:
    return schedule_words.asks(text)
