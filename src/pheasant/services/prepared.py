from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import change_events, run_store, spend_book
from pheasant.persistence import prepared as store
from pheasant.registry.kb_names import local_name
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, acting, agent_settings, draft_proposals, run_engine
from pheasant.services.errors import (
    InvalidRequest,
    PreparedItemChanged,
    PreparedItemNotFound,
)

DRAFT_FIX = "draft_fix"
SHOWN = (store.READY, store.DIGEST)
QUIET_REASONS = frozenset({"quiet", "paused", "budget", "large_sync", "old"})
FEWER_AFTER, QUIET_AFTER = 5, 10
IGNORED_DAYS = 7
COMPARE_DAYS = 28
LABELS = {
    "draft_fix": "Changes to your draft",
    "watch_change": "Answers you watch",
    "finding_look": "Findings to look at",
    "gap_assigned": "Questions assigned to you",
    "page_changed": "Pages behind your saved answers",
    "schedule_post": "Posts to approve",
    "schedule_result": "Scheduled tasks",
}
REASONS = {
    "digest": "Worth knowing, nothing to do",
    "less_used": "You have not used the last few of these",
    "change_limit": "One change reached many people",
    "hourly_limit": "More than this hour allows",
    "large_sync": "A large sync changed many pages at once",
    "old": "Happened more than a day ago",
    "quiet": "Nothing here needed you",
    "paused": "You paused this",
    "budget": "The spending limit was reached",
}


@dataclass(frozen=True)
class Action:
    apply: Callable[[ServiceContext, dict[str, Any], dict[str, Any], str], Any]
    current: Callable[[ServiceContext, dict[str, Any]], bool | None]
    unclear: Callable[[BaseException], bool] = lambda _error: False


@dataclass(frozen=True)
class Prepared:
    person: str
    kind: str
    subject: str
    subject_version: str
    title: str
    summary: str
    why: str
    request: dict[str, Any] = field(default_factory=dict)
    sources: list[dict[str, Any]] = field(default_factory=list)
    deadline: str | None = None
    job_id: str = ""


def _use_draft(
    context: ServiceContext, held: dict[str, Any], request: dict[str, Any], who: str
) -> Any:
    return draft_proposals.apply(context, held["subject"], request, acting.asserted(who))


def _draft_open(context: ServiceContext, held: dict[str, Any]) -> bool | None:
    return draft_proposals.still_wanted(context, held["subject"], held["request"])


ACTIONS: dict[str, Action] = {DRAFT_FIX: Action(_use_draft, _draft_open)}


def _today() -> str:
    return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


def level(state: Any, kb_id: str, person: str, kind: str) -> str:
    last = store.last_outcomes(state, kb_id, person, kind, QUIET_AFTER)
    good = {store.USED, store.EDITED, store.THEMSELVES}
    if len(last) >= QUIET_AFTER and not good & set(last):
        return store.QUIET
    if len(last) >= FEWER_AFTER and not good & set(last[:FEWER_AFTER]):
        return store.DIGEST
    return store.READY


def held_back(key: str, deadline: str | None = None) -> bool:
    if deadline:
        return False
    return int(hashlib.sha256(f"compare|{key}".encode()).hexdigest()[:8], 16) % 10 == 0


def place_for(context: ServiceContext, wanted: Prepared) -> str:
    kb_id = context.knowledge_base()
    if wanted.deadline is not None:
        return store.READY
    if held_back(f"{wanted.person}|{wanted.kind}|{wanted.subject}|{wanted.subject_version}"):
        return store.HELD
    at = level(context.state, kb_id, wanted.person, wanted.kind)
    if at != store.READY:
        return at
    most = agent_settings.rules(context).ready_items_per_day
    today = store.ready_since(context.state, kb_id, wanted.person, _today())
    return store.READY if today < most else store.DIGEST


def put(
    context: ServiceContext, wanted: Prepared, place: str | None = None, *, asked: bool = False
) -> dict[str, Any]:
    kb_id = context.knowledge_base()
    with context.state.conn:
        store.lock(context.state, kb_id, wanted.person)
        if asked:
            settled = store.READY
        else:
            settled = place_for(context, wanted) if place in (None, store.READY) else place
        store.lapse(context.state, kb_id, wanted.person, wanted.kind, wanted.subject)
        item_id = store.add(
            context.state,
            {
                "kb_id": kb_id,
                "place": settled,
                **{
                    name: getattr(wanted, name)
                    for name in (
                        *("person", "kind", "subject", "subject_version", "title", "summary"),
                        *("why", "request", "sources", "deadline", "job_id"),
                    )
                },
            },
        )
        if item_id and settled == store.READY:
            change_events.record(
                context.state,
                change_events.PREPARED,
                item_id,
                kb_id=kb_id,
                payload={"person": wanted.person},
            )
    return {"item": item_id, "place": settled}


def _installed() -> bool:
    from pheasant.extensions import installed_extensions

    return any(extension.id == "always-on" for extension in installed_extensions())


def shape(held: dict[str, Any]) -> dict[str, Any]:
    request = held["request"]
    return {
        "id": held["id"],
        "version": int(held["version"]),
        "digest": run_store.digest_of(request),
        "kind": held["kind"],
        "label": LABELS.get(held["kind"], held["kind"]),
        "subject": held["subject"],
        "title": held["title"],
        "summary": held["summary"],
        "why": held["why"],
        "edits": request.get("edits") or [],
        "text": request.get("text"),
        "destination": request.get("place"),
        "sources": [
            {**source, "source": local_name(str(source.get("source") or ""))}
            for source in held["sources"]
        ],
        "deadline": held["deadline"],
        "state": held["state"],
        "created_at": held["created_at"],
    }


def _open_pages(context: ServiceContext, found: list[dict[str, Any]], who: str) -> list[dict]:
    from pheasant.services.inventory_detail import _rows_for

    wanted = {(str(s.get("source")), str(s.get("path"))) for i in found for s in i["sources"]}
    if not wanted:
        return found
    ids = {}
    for source, path in wanted:
        rows = context.state.rows(
            "SELECT id FROM artifacts WHERE source_id=? AND relative_path=? LIMIT 1",
            (source, path),
        )
        if rows:
            ids[(source, path)] = str(rows[0]["id"])
    seen = _rows_for(context, sorted(set(ids.values())), acting.asserted(who), None)
    return [
        item
        for item in found
        if all(
            ids.get((str(s.get("source")), str(s.get("path")))) in (None, *seen)
            for s in item["sources"]
        )
    ]


def overview(context: ServiceContext, principal: str | None = None) -> dict[str, Any]:
    require_permission("knowledge.use")
    who, kb_id = acting.person(principal), context.knowledge_base()
    person = store.person_row(context.state, context.config.knowledge_base_id, who)
    if person is not None:
        acting.remember(context, who)
    found = _open_pages(context, store.items(context.state, kb_id, who), who)
    lines = _lines(context, who)
    digest = [line for line in lines if not line["quiet"]]
    quiet = [line for line in lines if line["quiet"]]
    trigger = context.state.rows(
        "SELECT state FROM run_triggers WHERE id=?", (run_store.person_trigger(who),)
    )
    held = run_store.switch(context.state, context.config.knowledge_base_id)
    config = context.config.agents
    return {
        "person": who,
        "available": bool(config.enabled and _installed()),
        "on": bool(person and person["always_on"]),
        "mode": held["mode"],
        "paused": bool(trigger and trigger[0]["state"] == run_store.PAUSED),
        "paused_for_everyone": bool(held.get("paused")),
        "still_running": agent_settings.still_running(context, who),
        "ready": [shape(item) for item in found if item["place"] == store.READY],
        "digest": [shape(item) for item in found if item["place"] == store.DIGEST],
        "digest_lines": digest,
        "quiet": {"events": sum(line["changes"] for line in quiet), "lines": quiet},
        "week": _week(context, who),
    }


def _lines(context: ServiceContext, who: str) -> list[dict[str, Any]]:
    since = (datetime.now(UTC).date() - timedelta(days=1)).isoformat()
    lines = []
    for row in context.state.rows(
        "SELECT d.*, t.kind FROM run_digest d LEFT JOIN run_triggers t ON t.id=d.trigger_id "
        "WHERE d.kb_id=? AND d.principal=? AND d.day>=? ORDER BY d.day DESC, d.updated_at DESC",
        (context.config.knowledge_base_id, who, since),
    ):
        reasons = json.loads(row["reasons_json"] or "{}")
        kind = str(row["kind"] or "")
        lines.append(
            {
                "day": row["day"],
                "kind": kind,
                "label": LABELS.get(kind, kind),
                "changes": int(row["changes"]),
                "examples": json.loads(row["examples_json"] or "[]"),
                "reasons": [REASONS.get(name, name) for name in sorted(reasons)],
                "quiet": set(reasons) <= QUIET_REASONS,
            }
        )
    return lines


def _week(context: ServiceContext, who: str) -> dict[str, Any]:
    current = agent_settings.rules(context)
    since = store.ago(days=7)
    counts = store.tally(context.state, context.knowledge_base(), since, who)
    shown = [row for row in counts if row["place"] in SHOWN and row["outcome"] != store.LAPSED]
    used = sum(int(r["n"]) for r in shown if r["outcome"] in (store.USED, store.EDITED))
    made = context.state.rows(
        "SELECT COUNT(*) FILTER (WHERE place='ready') AS ready, "
        "COUNT(*) FILTER (WHERE place='held') AS held FROM prepared_items "
        "WHERE kb_id=? AND person=? AND created_at>=? AND state<>'lapsed'",
        (context.knowledge_base(), who, since),
    )[0]
    week = agent_settings.shared_buckets(context, current, who)[1]
    spent = spend_book.used(context.state, [week.key]).get(week.key) or {}
    return {
        "used": used,
        "ready": int(made["ready"]),
        "held_back": int(made["held"]),
        "spent": round((spent.get("spent", 0) + spent.get("reserved", 0)) / 1_000_000, 2),
        "limit": current.person_weekly_limit,
    }


def turn(context: ServiceContext, on: bool, principal: str | None = None) -> dict[str, Any]:
    require_permission("knowledge.use")
    who = acting.person(principal)
    if on and not context.config.agents.enabled:
        raise InvalidRequest("the agent is off in this install (agents.enabled)")
    acting.remember(context, who, on)
    kb_id = context.config.knowledge_base_id
    run_store.add_trigger(context.state, kb_id, run_store.person_trigger(who), "person", who)
    for kind in ("draft_fix", "watch_change", "finding_look", "gap_assigned", "page_changed"):
        run_store.add_trigger(context.state, kb_id, f"{kind}:{who}", kind, who)
    return overview(context, who)


def act(
    context: ServiceContext,
    item_id: str,
    action: str,
    version: int,
    *,
    digest: str = "",
    edits: dict[str, str] | None = None,
    text: str | None = None,
    principal: str | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    who = acting.person(principal)
    held = store.item(context.state, item_id, who)
    if held is None or held["kb_id"] != context.knowledge_base():
        raise PreparedItemNotFound(item_id)
    if action == "not_useful":
        store.finish(context.state, held, store.NOT_USEFUL)
        _audit(context, held, who, store.NOT_USEFUL)
        return {"item": item_id, "state": store.NOT_USEFUL}
    if action != "use":
        raise InvalidRequest("action must be use or not_useful")
    known = ACTIONS.get(held["kind"])
    if known is None:
        raise InvalidRequest("there is nothing to use here; open its pages instead")
    if held["state"] != store.OPEN and held["state"] != store.USED:
        raise PreparedItemChanged(item_id)
    if not digest or digest != run_store.digest_of(held["request"]):
        raise PreparedItemChanged(item_id)
    request, changed = _chosen(held["request"], edits, text)

    def current_version() -> str | None:
        rows = context.state.rows(
            "SELECT version, state FROM prepared_items WHERE id=? FOR UPDATE", (item_id,)
        )
        if not rows or rows[0]["state"] not in (store.OPEN, store.USED):
            return None
        if rows[0]["state"] == store.OPEN and known.current(context, held) is False:
            return None
        return str(rows[0]["version"])

    try:
        sent = run_engine.approve(
            context,
            item_id,
            str(version),
            request,
            who,
            current_version,
            lambda approved: known.apply(context, held, approved, who),
            unclear=known.unclear,
        )
    except run_store.ItemChanged as exc:
        raise PreparedItemChanged(item_id) from exc
    if not sent["already"]:
        _audit(context, held, who, str(sent["state"]))
    if sent["state"] == "sent":
        store.finish(context.state, held, store.EDITED if changed else store.USED)
    elif sent["state"] == run_store.NOT_SURE:
        store.finish(context.state, held, store.NOT_SURE)
    elif sent["state"] == "failed" and not sent["already"]:
        context.state.execute(
            "UPDATE prepared_items SET version=version+1 WHERE id=? AND state='open'", (item_id,)
        )
    return {"item": item_id, **sent}


def _audit(context: ServiceContext, held: dict[str, Any], who: str, outcome: str) -> None:
    details = {"agent": "always-on", "work": held["kind"], "outcome": outcome}
    run_engine.note(context, "agent.item", str(held["id"]), who, details)


def _chosen(
    request: dict[str, Any], edits: dict[str, str] | None, text: str | None
) -> tuple[dict[str, Any], bool]:
    chosen, changed = dict(request), False
    if text is not None and "text" in request and text.strip() != str(request["text"]).strip():
        chosen["text"], changed = text.strip(), True
    if edits is not None and "edits" in request:
        kept = []
        for edit in request["edits"]:
            if edit["sentence"] in edits:
                own = " ".join(str(edits[edit["sentence"]]).split())
                kept.append({**edit, "text": own or edit["text"]})
        changed = changed or kept != request["edits"]
        chosen["edits"] = kept
    return chosen, changed


def sweep(context: ServiceContext) -> int:
    from pheasant.persistence import workspace_scope

    finished = 0
    with workspace_scope.pool():
        rows = context.state.rows(
            "SELECT * FROM prepared_items WHERE state='open' ORDER BY created_at LIMIT 500"
        )
        before, now = store.ago(days=IGNORED_DAYS), store.now()
        for row in rows:
            held = store.decoded(row)
            known = ACTIONS.get(held["kind"])
            wanted = known.current(context, held) if known else True
            if wanted is None:
                outcome = store.TOO_LATE
            elif not wanted:
                outcome = store.THEMSELVES
            elif held["deadline"] and held["deadline"] < now:
                outcome = store.TOO_LATE
            elif held["created_at"] < before:
                outcome = store.IGNORED
            else:
                continue
            finished += store.finish(context.state, held, outcome)
    return finished


def comparison(context: ServiceContext) -> dict[str, Any]:
    require_permission("settings.manage")
    rows = store.tally(context.state, context.knowledge_base(), store.ago(days=COMPARE_DAYS))
    kinds = []
    for kind in sorted({row["kind"] for row in rows}):
        mine = [row for row in rows if row["kind"] == kind and row["outcome"] != store.LAPSED]
        shown = [row for row in mine if row["place"] == store.READY]
        held = [row for row in mine if row["place"] == store.HELD]
        done = (store.USED, store.EDITED, store.THEMSELVES)
        kinds.append(
            {
                "kind": kind,
                "label": LABELS.get(kind, kind),
                "shown": sum(int(r["n"]) for r in shown),
                "shown_done": sum(int(r["n"]) for r in shown if r["outcome"] in done),
                "held_back": sum(int(r["n"]) for r in held),
                "held_back_done": sum(int(r["n"]) for r in held if r["outcome"] in done),
                "outcomes": {
                    name: sum(int(r["n"]) for r in shown if r["outcome"] == name)
                    for name in sorted({r["outcome"] for r in shown})
                },
            }
        )
    return {"days": COMPARE_DAYS, "kinds": kinds}
