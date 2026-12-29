from __future__ import annotations

import logging
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant import schedule_events as events
from pheasant.persistence import change_events, workspace_scope
from pheasant.persistence import schedules as store
from pheasant.persistence.change_events import Cause
from pheasant.registry.kb_names import local_name, owner_of
from pheasant.schedule_rule import from_dict
from pheasant.services import ServiceContext, agent_settings, manage_hear
from pheasant.services.errors import InvalidRequest
from pheasant.telemetry import spend

logger = logging.getLogger(__name__)
AT_ONCE = 1_000
OWN_SOURCES = frozenset({"artifacts", "artifact-records"})
EXPIRES_WITHIN = timedelta(days=3)


def about(context: ServiceContext, rule: Any) -> Any:
    if not rule.about:
        return rule
    kb_id = context.knowledge_base()
    if manage_hear._plain(rule.about) in {
        manage_hear._plain(one) for one in (kb_id, _name(context, kb_id))
    }:
        return replace(rule, about="")
    found = manage_hear._source(context, kb_id, rule.about)
    if found is None:
        raise InvalidRequest(f"there is no source called {rule.about} in this knowledge base")
    return replace(rule, about=found)


def _name(context: ServiceContext, kb_id: str) -> str:
    rows = context.state.rows("SELECT name FROM knowledge_bases WHERE id=?", (kb_id,))
    return str(rows[0]["name"] or kb_id) if rows else kb_id


def look(context: ServiceContext, now: datetime | None = None) -> int:
    held = store.waiting_for_events(context.state)
    if not held:
        store.forget_position(context.state)
        return 0
    moment = now or datetime.now(UTC)
    rules = agent_settings.rules(context)
    due = moment + timedelta(seconds=float(rules.join_seconds))
    woken = _looked_up(context, held, moment)
    count = store.wake(context.state, moment, woken) if woken else 0
    before = store.position(context.state)
    with workspace_scope.pool():
        found = change_events.settled(context.state, before, AT_ONCE, kinds=events.KINDS)
    if not found:
        return count
    after = (int(found[-1]["txid"]), int(found[-1]["seq"]))
    configured = context.config.knowledge_base_id
    wakes = {}
    for one in held:
        rule = from_dict(one["rule"])
        hits = [event for event in found if _wakes(one, rule, event, configured, rules)]
        if hits:
            wakes[one["id"]] = _why(hits)
    return count + store.wake(context.state, due, wakes, (before, after))


def _wakes(
    held: dict[str, Any], rule: Any, event: dict[str, Any], configured: str, rules: Any
) -> bool:
    if event["kind"] not in events.EVENTS[rule.on].kinds:
        return False
    cause = change_events.carried(event.get("cause"))
    if cause is not None:
        if f"schedule:{held['id']}" in cause.chain.split():
            return False
        if cause.depth >= rules.max_cause_depth:
            return False
    if rule.on in events.ABOUT_A_SOURCE:
        source = str(event.get("source_id") or (event.get("payload") or {}).get("source") or "")
        if rule.about:
            return source == rule.about
        return owner_of(source, configured) == held["kb_id"] and (
            local_name(source) not in OWN_SOURCES
        )
    if rule.on == events.SCHEDULE:
        theirs = (event.get("payload") or {}).get("person") == held["owner"]
        return theirs and event["item_id"] != held["id"]
    return str(event.get("kb_id") or configured) == held["kb_id"]


def _why(hits: list[dict[str, Any]]) -> dict[str, Any]:
    causes = [one for hit in hits if (one := change_events.carried(hit.get("cause")))]
    chain = " ".join(dict.fromkeys(name for one in causes for name in one.chain.split()))
    cause = Cause(causes[0].root, max(one.depth for one in causes), chain=chain) if causes else None
    return {
        "count": len(hits),
        "items": [str(hit["item_id"]) for hit in hits[:10]],
        "cause": asdict(cause) if cause else None,
    }


def _looked_up(
    context: ServiceContext, held: list[dict[str, Any]], moment: datetime
) -> dict[str, dict[str, Any]]:
    wanted = {one["id"]: from_dict(one["rule"]).on for one in held}
    found: dict[str, list[str]] = {}
    if events.SPENDING in wanted.values() and (key := _spending(context, moment)):
        found[events.SPENDING] = [key]
    if events.EXPIRING in wanted.values():
        found[events.EXPIRING] = _expiring(context, moment)
    woken = {}
    for one in held:
        keys = found.get(wanted[one["id"]], [])
        if wanted[one["id"]] == events.EXPIRING:
            keys = [key for key in keys if key.startswith(f"{one['kb_id']}|")]
        fresh = store.not_seen(context.state, one["id"], keys)
        if fresh:
            woken[one["id"]] = {"count": len(fresh), "items": fresh, "cause": None}
    return woken


def _spending(context: ServiceContext, moment: datetime) -> str:
    bucket = spend.GUARD.month_bucket()
    if bucket is None or not bucket.limit_micros:
        return ""
    share = agent_settings.rules(context).notice_share
    if bucket.floor_micros < bucket.limit_micros * share:
        return ""
    return f"spending|{moment:%Y-%m}"


def _expiring(context: ServiceContext, moment: datetime) -> list[str]:
    with workspace_scope.pool():
        rows = context.state.rows(
            "SELECT kb_id, expires_at FROM knowledge_base_lifecycle WHERE status='active' "
            "AND expires_at IS NOT NULL AND expires_at<=?",
            ((moment + EXPIRES_WITHIN).isoformat(),),
        )
    return [f"{row['kb_id']}|{row['expires_at']}" for row in rows]
