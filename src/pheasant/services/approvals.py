from __future__ import annotations

from typing import Any

from pheasant.persistence import approvals as store
from pheasant.security import workers
from pheasant.security.authorization import require_permission
from pheasant.security.identity import (
    API_TOKEN,
    ENTRA_SSO,
    ENTRA_TOKEN,
    LOCAL_SESSION,
    WORKPLACE_LINK,
    current_identity,
)
from pheasant.services import (
    ServiceContext,
    acting,
    agent_actions,
    agent_scope,
    agent_settings,
    deleting,
)
from pheasant.services.errors import ApprovalNotFound, ApprovalSettled, PersonNeeded

SIGNED_IN = frozenset({ENTRA_SSO, ENTRA_TOKEN, LOCAL_SESSION})
WAITING = (store.WAITING, store.RUNNING)
PAGE = 200


def by_a_person() -> bool:
    from pheasant.telemetry.usage import current_channel

    if current_channel() in ("mcp", "a2a"):
        return False
    identity = current_identity()
    if identity is None:
        return workers.unattended() and workers.acting() is None
    if identity.method in SIGNED_IN:
        return True
    return identity.method == API_TOKEN and not workers.DOOR.names_required


def may_press(held: dict[str, Any] | None) -> bool:
    if by_a_person():
        return True
    identity = current_identity()
    linked = identity is not None and identity.method == WORKPLACE_LINK
    return linked and held is not None and int(held["level"]) < agent_actions.DELETE


def link(context: ServiceContext, approval: str) -> str:
    return page(context, f"/agent?approval={approval}")


def page(context: ServiceContext, path: str) -> str:
    entra = getattr(context.config.security, "entra", None)
    base = str(getattr(entra, "public_url", None) or "").rstrip("/")
    if not base:
        base = str(getattr(context.config.server.a2a, "public_url", None) or "").rstrip("/")
    return f"{base}{path}"


def ask(
    context: ServiceContext,
    session: str,
    shown: dict[str, Any],
    code: str,
    where: tuple[str, str | None],
    step: str | None,
    items: list[deleting.Item],
) -> str:
    from pheasant.services.agent_gate import private_owner, safe

    scope, kb_id = where
    kept = ("title", "rows", "warnings", "items", "danger", "confirm", "then_says", "total")
    kept += ("of_list", "step")
    values = {
        "session_id": session,
        "step_id": step,
        "principal": acting.person(None),
        "kb_id": kb_id,
        "private_owner": private_owner(context, kb_id),
        "scope": scope,
        "level": shown["level"],
        "code": code,
        "action": shown["action"],
        "then": shown.get("then"),
        "shown": safe({name: shown[name] for name in kept if name in shown}),
    }
    hours = float(agent_settings.rules(context).approval_hours)
    return store.add(context.state, values, [one.row() for one in items], hours)


def _names(context: ServiceContext) -> list[str]:
    from pheasant.services import workspace_agent

    return list(workspace_agent.names(context))


def _mine(context: ServiceContext, approval: str) -> dict[str, Any]:
    held = store.get(context.state, approval, _names(context))
    if held is None:
        raise ApprovalNotFound(approval)
    return _lapsed(held)


def _lapsed(held: dict[str, Any]) -> dict[str, Any]:
    if held["state"] == store.WAITING and held["expires_at"] <= store.now():
        return {**held, "state": store.LAPSED}
    return held


def of_code(context: ServiceContext, session: str, code: str) -> dict[str, Any] | None:
    held = store.by_code(context.state, session, code, _names(context))
    return _lapsed(held) if held else None


def _shown(context: ServiceContext, held: dict[str, Any]) -> dict[str, Any]:
    names = ("id", "state", "level", "created_at", "expires_at", "decided_by", "decided_how")
    return {
        **{name: held[name] for name in names},
        **held["shown"],
        "session": held["session_id"],
        "knowledge_base": held["kb_id"],
        "action": held["action"],
        "result": held["result"] or None,
        "link": link(context, held["id"]),
        "can_press": held["state"] in WAITING and may_press(held),
    }


def listing(context: ServiceContext, everything: bool = False) -> dict[str, Any]:
    require_permission("knowledge.use")
    states = WAITING if not everything else (*WAITING, store.DONE, store.DECLINED, store.LAPSED)
    held = [_lapsed(one) for one in store.listed(context.state, _names(context), states, PAGE)]
    return {
        "approvals": [
            _shown(context, one)
            for one in held
            if (everything or one["state"] in WAITING) and not one["shown"].get("of_list")
        ]
    }


def read(context: ServiceContext, approval: str, after: int = -1) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = _mine(context, approval)
    rows = store.items(context.state, approval, after=after, limit=PAGE)
    counts = store.counts(context.state, approval)
    return {
        **_shown(context, held),
        "named": [
            {name: row[name] for name in ("n", "kind", "label", "state", "note")} for row in rows
        ],
        "total": sum(counts.values()),
        "counts": counts,
        "next": rows[-1]["n"] if len(rows) == PAGE else None,
    }


def decide(
    context: ServiceContext,
    approval: str,
    yes: bool,
    everything: bool = False,
    channel: str = "api",
) -> dict[str, Any]:
    from pheasant.services import agent_session, manage_talk

    require_permission("knowledge.use")
    held = _mine(context, approval)
    if not may_press(held):
        raise PersonNeeded(link(context, approval))
    if held["state"] not in WAITING:
        raise ApprovalSettled(held["state"])
    if told := _of_list(context, held, yes, channel):
        return told
    if not yes:
        if not store.end(context.state, approval, store.DECLINED, {}, acting.person(None)):
            raise ApprovalSettled(store.DONE)
        return {"done": False, "state": store.DECLINED, "says": "Nothing was changed."}
    here = held["kb_id"] if held["scope"] != agent_scope.WORKSPACE else None
    scope = agent_scope.resolve(context, held["scope"], here)
    with agent_session.bound(held["session_id"]):
        return manage_talk.run(
            context,
            held["action"],
            held["code"],
            scope,
            held["then"] or None,
            everything,
            session=held["session_id"],
            channel=channel,
            how="approved",
        )


def _of_list(
    context: ServiceContext, held: dict[str, Any], yes: bool, channel: str
) -> dict[str, Any] | None:
    from pheasant.services import step_runner

    list_id = held["shown"].get("list") or held["shown"].get("of_list")
    if not list_id:
        return None
    if not yes:
        step_runner.decline(context, list_id)
        return {"done": False, "state": store.DECLINED, "says": "Nothing was changed."}
    if step := held["shown"].get("step"):
        step_runner.press(context, list_id, [int(step)], channel=channel, how="approved")
    else:
        step_runner.press(context, list_id, approval=held["id"], channel=channel, how="approved")
    return step_runner.outcome(context, list_id, held["action"])


def require_person(context: ServiceContext, held: dict[str, Any] | None) -> None:
    if not may_press(held):
        raise PersonNeeded(link(context, held["id"]) if held else "")


def reopen(context: ServiceContext, held: dict[str, Any]) -> None:
    store.again(context.state, held["id"], {})


def begin(context: ServiceContext, held: dict[str, Any], how: str) -> None:
    if held["state"] not in WAITING or not store.start(
        context.state, held["id"], acting.person(None), how
    ):
        now = store.get(context.state, held["id"], [held["principal"]]) or held
        raise ApprovalSettled(_lapsed(now)["state"])


def finished(context: ServiceContext, held: dict[str, Any], done: dict[str, Any]) -> None:
    to = store.WAITING if done.get("left") else store.DONE
    kept = {name: done[name] for name in ("says", "step", "deleted", "left_out") if name in done}
    if to == store.WAITING:
        store.again(context.state, held["id"], kept)
    else:
        store.end(context.state, held["id"], to, kept)
