from __future__ import annotations

import json
from dataclasses import asdict, fields
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.config.agents import AgentsSettings
from pheasant.persistence import run_store, spend_book, workspace_scope
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, audit
from pheasant.services.errors import AgentsNotReady, InvalidRequest

FIXED = frozenset({"enabled", "schedules_enabled"})
ADMIN_ONLY = frozenset(
    {
        "approval_hours",
        "hold_days",
        "delete_batch",
        "second_press",
        "tab_actions_first",
        "first_step_early",
        "keys_delete_at_once",
        "tools_delete_at_once",
        "session_words_days",
        "runs_per_person",
        "own_agent_addresses",
        "own_agent_tools",
        "schedules_act",
        "schedules_per_person",
        "schedules_per_workspace",
        "workspace_schedules",
        "jobs_per_workspace_per_hour",
        "workspace_daily_limit",
        "workspace_takeover_days",
    }
)
WIDENS = frozenset({"schedules_act", "workspace_schedules"})
CEILINGS = frozenset(
    {
        "schedules_per_person",
        "schedules_per_workspace",
        "jobs_per_workspace_per_hour",
        "workspace_daily_limit",
    }
)
CHANGEABLE = tuple(item.name for item in fields(AgentsSettings) if item.name not in FIXED)
MICROS = 1_000_000


def _install(context: ServiceContext) -> str:
    return context.config.knowledge_base_id


def rules(context: ServiceContext) -> AgentsSettings:
    saved = run_store.switch(context.state, _install(context)).get("settings") or {}
    known = {name: value for name, value in saved.items() if name in CHANGEABLE}
    return AgentsSettings(**{**asdict(context.config.agents), **known})


def _store(context: ServiceContext, changes: dict[str, Any], actor: str | None) -> dict[str, Any]:
    kb_id, now = _install(context), run_store.stamp()
    with workspace_scope.pool(), context.state.conn:
        context.state.conn.execute(
            "INSERT INTO region_settings(kb_id, section, data_json, updated_at, updated_by) "
            "VALUES(?,?,'{}',?,?) ON CONFLICT(kb_id, section) DO NOTHING",
            (kb_id, run_store.SECTION, now, actor),
        )
        rows = context.state.rows(
            "SELECT data_json FROM region_settings WHERE kb_id=? AND section=? FOR UPDATE",
            (kb_id, run_store.SECTION),
        )
        saved = {**json.loads(rows[0]["data_json"] or "{}"), **changes}
        context.state.conn.execute(
            "UPDATE region_settings SET data_json=?, updated_at=?, updated_by=? "
            "WHERE kb_id=? AND section=?",
            (json.dumps(saved, sort_keys=True), now, actor, kb_id, run_store.SECTION),
        )
    return saved


def update(context: ServiceContext, changes: dict[str, Any], actor: str | None) -> dict[str, Any]:
    require_permission("settings.manage")
    if ADMIN_ONLY & set(changes):
        require_permission("security.manage")
    unknown = sorted(set(changes) - set(CHANGEABLE))
    if not changes or unknown:
        raise InvalidRequest(
            f"unknown agent setting(s): {', '.join(unknown)}; known: {', '.join(CHANGEABLE)}"
        )
    saved = dict(run_store.switch(context.state, _install(context)).get("settings") or {})
    for name, value in changes.items():
        if value is None:
            saved.pop(name, None)
        else:
            saved[name] = value
    try:
        AgentsSettings(**{**asdict(context.config.agents), **saved})
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(str(exc)) from exc
    _by_hand_to_widen(context, changes)
    _store(context, {"settings": saved}, actor)
    audit.record(
        context.state,
        "agents.settings",
        "agents",
        _install(context),
        knowledge_base=_install(context),
        details={"changes": changes},
        actor=actor,
    )
    return describe(context)


def _by_hand_to_widen(context: ServiceContext, changes: dict[str, Any]) -> None:
    from pheasant.services import approvals
    from pheasant.services.errors import PersonNeeded

    held, first = rules(context), context.config.agents
    raised = [
        name
        for name, value in changes.items()
        if (name in WIDENS and (getattr(first, name) if value is None else value))
        or (
            name in CEILINGS
            and float(getattr(first, name) if value is None else value) > getattr(held, name)
        )
    ]
    if raised and not approvals.by_a_person():
        raise PersonNeeded(approvals.page(context, "/admin?tab=schedules"))


def set_mode(context: ServiceContext, mode: str, actor: str | None) -> dict[str, Any]:
    require_permission("settings.manage")
    held = run_store.switch(context.state, _install(context))
    if mode not in (run_store.OFF, run_store.COUNTING, run_store.RUNNING):
        raise InvalidRequest("mode must be off, counting or running")
    if mode != run_store.OFF and not (
        context.config.agents.enabled or context.config.agents.schedules_enabled
    ):
        raise AgentsNotReady("agents are off in this install (agents.enabled)")
    if mode == held["mode"]:
        return describe(context)
    change: dict[str, Any] = {"mode": mode}
    if mode == run_store.COUNTING:
        change["counting_since"] = run_store.stamp()
    if mode == run_store.RUNNING:
        ready = ready_at(context, held)
        if ready is None:
            raise AgentsNotReady("start with counting; it shows what the agent would do and cost")
        if datetime.now(UTC) < ready:
            raise AgentsNotReady(
                f"counting ends {ready.isoformat(timespec='minutes')}; it can run after that"
            )
    _store(context, change, actor)
    audit.record(
        context.state,
        f"agents.{mode}",
        "agents",
        _install(context),
        knowledge_base=_install(context),
        details={"from": held["mode"]},
        actor=actor,
    )
    return describe(context)


def ready_at(context: ServiceContext, held: dict[str, Any]) -> datetime | None:
    since = held.get("counting_since")
    if held["mode"] != run_store.COUNTING or not since:
        return None
    return datetime.fromisoformat(since) + timedelta(hours=rules(context).trial_hours)


def pause_all(context: ServiceContext, paused: bool, actor: str | None) -> dict[str, Any]:
    require_permission("settings.manage")
    _store(context, {"paused": bool(paused)}, actor)
    audit.record(
        context.state,
        "agents.paused" if paused else "agents.resumed",
        "agents",
        _install(context),
        knowledge_base=_install(context),
        details={"for": "everyone"},
        actor=actor,
    )
    return describe(context)


def pause_person(context: ServiceContext, principal: str, paused: bool) -> dict[str, Any]:
    require_permission("knowledge.use")
    if not principal:
        raise InvalidRequest("sign in to pause your own work")
    trigger = run_store.person_trigger(principal)
    run_store.add_trigger(context.state, _install(context), trigger, "person", principal)
    run_store.set_trigger(
        context.state,
        trigger,
        run_store.PAUSED if paused else run_store.ACTIVE,
        "by you" if paused else None,
    )
    audit.record(
        context.state,
        "agents.paused" if paused else "agents.resumed",
        "agents",
        trigger,
        knowledge_base=_install(context),
        details={"for": principal},
        actor=principal,
    )
    return {"paused": paused, "still_running": still_running(context, principal)}


def still_running(context: ServiceContext, principal: str | None = None) -> list[dict[str, Any]]:
    clause, params = (" AND principal=?", (principal,)) if principal else ("", ())
    with workspace_scope.pool():
        rows = context.state.rows(
            "SELECT id, kind, principal, claimed_at FROM run_jobs WHERE kb_id=? "
            f"AND state='running'{clause} ORDER BY claimed_at",
            (_install(context), *params),
        )
    return [dict(row) for row in rows]


def describe(context: ServiceContext) -> dict[str, Any]:
    held = run_store.switch(context.state, _install(context))
    ready = ready_at(context, held)
    current = rules(context)
    return {
        "enabled": bool(context.config.agents.enabled),
        "schedules_enabled": bool(context.config.agents.schedules_enabled),
        "mode": held["mode"],
        "paused": bool(held.get("paused")),
        "counting_since": held.get("counting_since"),
        "ready_at": ready.isoformat() if ready else None,
        "settings": {name: getattr(current, name) for name in CHANGEABLE},
        "changed": sorted(held.get("settings") or {}),
        "trial": trial(context, held, current),
    }


def trial(
    context: ServiceContext, held: dict[str, Any], current: AgentsSettings
) -> dict[str, Any] | None:
    if not held.get("counting_since"):
        return None
    with workspace_scope.pool():
        rows = context.state.rows(
            "SELECT kind, COUNT(*) AS jobs, COUNT(DISTINCT principal) AS people FROM run_jobs "
            "WHERE kb_id=? AND state='counted' AND created_at>=? GROUP BY kind ORDER BY kind",
            (_install(context), held["counting_since"]),
        )
        lines = context.state.rows(
            "SELECT COALESCE(SUM(changes),0)::bigint AS n FROM run_digest "
            "WHERE kb_id=? AND updated_at>=?",
            (_install(context), held["counting_since"]),
        )
    kinds = [
        {**dict(row), "at_most_cost": round(int(row["jobs"]) * _limit(current, row["kind"]), 2)}
        for row in rows
    ]
    return {
        "jobs": sum(int(row["jobs"]) for row in kinds),
        "kinds": kinds,
        "in_digest": int(lines[0]["n"]),
        "at_most_cost": round(sum(row["at_most_cost"] for row in kinds), 2),
        "model_calls": 0,
    }


def _limit(current: AgentsSettings, kind: str) -> float:
    return current.scheduled_run_limit if kind.startswith("schedule") else current.item_limit


def buckets(
    context: ServiceContext, current: AgentsSettings, kind: str, job_id: str, principal: str
) -> tuple[spend_book.Bucket, ...]:
    return (
        spend_book.Bucket(
            f"job:{job_id}", "this item's budget", round(_limit(current, kind) * MICROS)
        ),
        *shared_buckets(context, current, principal),
    )


def shared_buckets(
    context: ServiceContext, current: AgentsSettings, principal: str
) -> tuple[spend_book.Bucket, ...]:
    today = datetime.now(UTC).date()
    year, week, _day = today.isocalendar()
    kb_id = _install(context)
    month = spend_book.Bucket(
        f"auto-month:{kb_id}:{today.isoformat()[:7]}",
        "this month's limit for work that runs by itself",
        round(current.monthly_limit * MICROS),
    )
    if principal.startswith("workspace-agent:"):
        return (
            spend_book.Bucket(
                f"person-day:{principal}:{today.isoformat()}",
                "the Workspace agent's daily limit",
                round(current.workspace_daily_limit * MICROS),
            ),
            month,
        )
    return (
        spend_book.Bucket(
            f"person-day:{principal}:{today.isoformat()}",
            "your daily limit",
            round(current.person_daily_limit * MICROS),
        ),
        spend_book.Bucket(
            f"person-week:{principal}:{year}-W{week:02d}",
            "your weekly limit",
            round(current.person_weekly_limit * MICROS),
        ),
        month,
    )
