from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import run_store, workspace_scope
from pheasant.persistence import schedules as store
from pheasant.security import workers
from pheasant.security.authorization import (
    ROLE_PERMISSIONS,
    allowed,
    permissions,
    require_permission,
)
from pheasant.security.identity import Identity
from pheasant.services import (
    ServiceContext,
    acting,
    agent_actions,
    agent_settings,
    approvals,
    audit,
    setting_scopes,
    watch_notices,
)
from pheasant.services.errors import (
    AgentsNotReady,
    InvalidRequest,
    PersonNeeded,
    WorkspaceAgentLimits,
)

SECTION, METHOD, PREFIX = "workspace_agent", "workspace_agent", "workspace-agent:"
FIELDS = ("name", "may", "knowledge_bases", "people")
NAME = "Workspace agent"
SECURITY = "security.manage"
ROLE = "Contributor"
UNANSWERED, NEEDS_YES = "nobody_answers", "workspace_agent_asks"
NAME_LIMIT = 60


def principal(context: ServiceContext) -> str:
    return PREFIX + setting_scopes.workspace_key(context)


def is_agent(who: str | None) -> bool:
    return str(who or "").startswith(PREFIX)


def _saved(context: ServiceContext, who: str) -> dict[str, Any]:
    with workspace_scope.pool():
        rows = context.state.rows(
            "SELECT data_json FROM region_settings WHERE kb_id=? AND section=?",
            (who.removeprefix(PREFIX), SECTION),
        )
    held = json.loads(rows[0]["data_json"] or "{}") if rows else {}
    return {
        "name": str(held.get("name") or NAME),
        "may": list(held.get("may") or []),
        "knowledge_bases": list(held.get("knowledge_bases") or []),
        "people": dict(held.get("people") or {}),
    }


def name(context: ServiceContext, who: str) -> str | None:
    return _saved(context, who)["name"] if is_agent(who) else None


def may_manage(context: ServiceContext) -> bool:
    return allowed(SECURITY) and not is_agent(acting.person(None))


def _still_admin(context: ServiceContext, who: str, kept: dict[str, Any]) -> bool:
    try:
        found = acting.identity_of(context, who, kept or None)
    except acting.AccessLost:
        return False
    return found is None or SECURITY in permissions(found)


def answering(context: ServiceContext, who: str) -> list[str]:
    people = _saved(context, who)["people"]
    return [person for person, kept in people.items() if _still_admin(context, person, kept)]


def tickable() -> list[agent_actions.Action]:
    most = ROLE_PERMISSIONS[ROLE] - workers.NEVER
    return [
        one
        for one in agent_actions.every().values()
        if one.right in most and one.level > agent_actions.PREPARE
    ]


def identity(context: ServiceContext, who: str) -> Identity:
    held = _saved(context, who)
    if not agent_settings.rules(context).workspace_schedules or not answering(context, who):
        raise acting.AccessLost(who)
    ticked = {agent_actions.of(name).right for name in held["may"] if name in agent_actions.every()}
    return Identity(
        principal=who,
        method=METHOD,
        display_name=held["name"],
        roles=(ROLE,),
        permissions=tuple(sorted(({"knowledge.use"} | ticked) - workers.NEVER)),
        client_name="does what Admins scheduled",
    )


def names(context: ServiceContext) -> tuple[str, ...]:
    me = acting.person(None)
    if is_agent(me) or not allowed(SECURITY):
        return (me,)
    who = principal(context)
    people = _saved(context, who)["people"]
    return (me, who) if me in people else (me,)


def require_admin(context: ServiceContext) -> str:
    require_permission(SECURITY)
    if not agent_settings.rules(context).workspace_schedules:
        raise AgentsNotReady(
            "workspace schedules are off; an Admin turns them on in Admin, Agents, Schedules"
        )
    who = principal(context)
    if not answering(context, who):
        raise AgentsNotReady(
            "nobody answers for the Workspace agent yet; an Admin signs in and takes it on first"
        )
    return who


@contextmanager
def as_agent(context: ServiceContext, who: str) -> Iterator[None]:
    if not is_agent(who):
        yield
        return
    with acting.as_person(context, who):
        yield


def require_within(context: ServiceContext, who: str, kb_id: str, steps: Any) -> None:
    from pheasant.registry.kb_names import owner_of

    if not is_agent(who):
        return
    held, configured = _saved(context, who), context.config.knowledge_base_id
    reached = {kb_id}
    for one in steps:
        if one["do"] not in held["may"]:
            raise WorkspaceAgentLimits(f"{agent_actions.of(one['do']).does} is not ticked for it")
        reached |= {str(one[key]) for key in ("knowledge_base", "copy_from") if one.get(key)}
        if one.get("source"):
            reached.add(owner_of(str(one["source"]), configured))
    for one in sorted(reached - set(held["knowledge_bases"])):
        raise WorkspaceAgentLimits(f"the knowledge base {one} is not ticked for it")


def describe(context: ServiceContext) -> dict[str, Any]:
    require_permission(SECURITY)
    who, rules = principal(context), agent_settings.rules(context)
    held = _saved(context, who)
    good = set(answering(context, who))
    return {
        "on": rules.workspace_schedules,
        "principal": who,
        "name": held["name"],
        "may": held["may"],
        "knowledge_bases": held["knowledge_bases"],
        "people": [{"person": one, "answers": one in good} for one in sorted(held["people"])],
        "you_answer": acting.person(None) in good,
        "can_change": approvals.by_a_person(),
        "used": store.counted(context.state, who),
        "most": rules.schedules_per_workspace,
        "actions": [
            {
                "do": one.name,
                "does": one.does,
                "area": one.area,
                "asks_first": one.level >= agent_actions.REACH,
            }
            for one in tickable()
        ],
        "bases": _offered(context),
    }


def _offered(context: ServiceContext) -> list[dict[str, str]]:
    from pheasant.services import knowledge_bases

    return [
        {"id": str(one["id"]), "name": str(one.get("name") or one["id"])}
        for one in knowledge_bases.list_all(context)
        if str(one.get("visibility") or "everyone") == "everyone"
        and one["kind"] not in {"served", "virtual", "composed", "task"}
    ]


def update(context: ServiceContext, changes: dict[str, Any]) -> dict[str, Any]:
    require_permission(SECURITY)
    if not approvals.by_a_person():
        raise PersonNeeded(approvals.page(context, "/schedules?view=workspace"))
    unknown = sorted(set(changes) - {"name", "may", "knowledge_bases", "answer"})
    if unknown or not changes:
        raise InvalidRequest("change its name, may, knowledge_bases or answer (true or false)")
    who, me = principal(context), acting.person(None)
    held = _saved(context, who)
    if "name" in changes:
        held["name"] = " ".join(str(changes["name"] or NAME).split())[:NAME_LIMIT] or NAME
    if "may" in changes:
        held["may"] = _known(changes["may"], [one.name for one in tickable()], "action")
    if "knowledge_bases" in changes:
        offered = [one["id"] for one in _offered(context)]
        held["knowledge_bases"] = _known(changes["knowledge_bases"], offered, "knowledge base")
    if "answer" in changes:
        held["people"].pop(me, None)
        if changes["answer"]:
            held["people"][me] = acting.sign_in(context)
    where = setting_scopes.target(context, SECTION, FIELDS, {}, None, "workspace", held)
    setting_scopes.store(context, where, SECTION, held, me)
    told = {name: value for name, value in changes.items() if name != "answer"}
    if "answer" in changes:
        told["answers"] = {me: bool(changes["answer"])}
    audit.record(
        context.state,
        "agents.workspace_agent",
        "agents",
        who,
        knowledge_base=context.config.knowledge_base_id,
        details={"changes": told},
        actor=me,
    )
    look(context)
    return describe(context)


def _known(asked: Any, offered: list[str], what: str) -> list[str]:
    if not isinstance(asked, (list, tuple)):
        raise InvalidRequest(f"list each {what} by name")
    names = list(dict.fromkeys(str(one) for one in asked))
    strange = [one for one in names if one not in offered]
    if strange:
        raise InvalidRequest(f"the Workspace agent cannot have this {what}: {', '.join(strange)}")
    return names


def tell(context: ServiceContext, who: str, schedule_id: str, reason: str) -> None:
    if not is_agent(who):
        return
    for person in answering(context, who):
        watch_notices.about_agents(context, person, schedule_id, reason)


def look(context: ServiceContext, now: datetime | None = None) -> None:
    moment = now or datetime.now(UTC)
    held = store.of_agents(context.state, PREFIX)
    if not held:
        return
    days = timedelta(days=float(agent_settings.rules(context).workspace_takeover_days))
    good = {who: bool(answering(context, who)) for who in {one["owner"] for one in held}}
    for one in held:
        if not good[one["owner"]]:
            _pause(context, one["id"])
            continue
        made = one["identity"].get("made_by") or {}
        lost = one["identity"].get("lost_at")
        if _still_admin(context, str(made.get("principal") or acting.ANONYMOUS), made):
            if lost:
                store.note_identity(context.state, one["id"], {"made_by": made})
        elif not lost:
            store.note_identity(
                context.state, one["id"], {"made_by": made, "lost_at": store.stamp(moment)}
            )
            tell(context, one["owner"], one["id"], UNANSWERED)
        elif datetime.fromisoformat(lost) + days <= moment:
            _pause(context, one["id"])
            tell(context, one["owner"], one["id"], "trigger_paused")


def _pause(context: ServiceContext, schedule_id: str) -> None:
    store.pause(context.state, schedule_id, UNANSWERED)
    run_store.set_trigger(
        context.state, f"schedule:{schedule_id}", run_store.PAUSED, "nobody answers for it"
    )
