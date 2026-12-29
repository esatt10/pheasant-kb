from __future__ import annotations

import csv
import io
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import agent_records as records
from pheasant.security.authorization import allowed, require_permission
from pheasant.services import (
    ServiceContext,
    acting,
    agent_adding,
    agent_gate,
    agent_session,
    audit,
    manage_more,
)
from pheasant.services.errors import (
    InvalidRequest,
    NotPermitted,
    ReasonNeeded,
    SessionElsewhere,
    SessionNeeded,
    SessionNotFound,
    StepNotFound,
    StepSettled,
)

ASK, AGENT = "ask", "agent"
PAGE = 100
PERIODS = ("day", "week", "month")
COST_ROWS = 1_000
PRIVATE_LEFT_OUT = "Work in other people's private knowledge bases is not counted here."
TITLE = 90
REASON = (8, 400)


def person() -> str:
    return acting.person(None)


def _names(context: ServiceContext, principal: str | None = None) -> tuple[str, ...]:
    from pheasant.services import workspace_agent

    return (acting.person(principal), *workspace_agent.names(context))


def open_for(
    context: ServiceContext,
    session: str | None,
    place: str,
    channel: str,
    principal: str | None = None,
) -> dict[str, Any]:
    named = (session or "").strip() or f"s-{uuid.uuid4().hex}"
    with agent_session.bound(named):
        held = records.open_session(context.state, named, acting.person(principal), place, channel)
    if held is None:
        raise SessionNotFound(named)
    if held["place"] != place:
        raise SessionElsewhere(named)
    return held


def titled(context: ServiceContext, session: str, text: str) -> None:
    from pheasant.security.content_guard import without_secrets

    title = " ".join(without_secrets(text).split())[:TITLE]
    records.name_session(context.state, session, title)


def mine(
    context: ServiceContext, session: str | None, principal: str | None = None
) -> dict[str, Any]:
    if not (session or "").strip():
        raise SessionNeeded()
    held = records.session(context.state, str(session).strip())
    if held is None or held["principal"] not in _names(context, principal):
        raise SessionNotFound(str(session))
    return held


def require_latest(held: dict[str, Any]) -> None:
    if day := (held["settings"] or {}).get("as_of"):
        raise InvalidRequest(
            f"This session looks at {day}, so nothing is changed. Go back to the latest first."
        )


def settings(context: ServiceContext, session: str) -> dict[str, Any]:
    from pheasant.services import session_settings

    require_permission("knowledge.use")
    held = records.session(context.state, session)
    if held is not None and held["principal"] not in _names(context):
        raise SessionNotFound(session)
    told = session_settings.describe(context, held["settings"] if held else {})
    return {**told, "id": session, "spent": _dollars(records.spent(context.state, session))}


def change_settings(
    context: ServiceContext, session: str, changes: Any, place: str, channel: str
) -> dict[str, Any]:
    from pheasant.services import session_settings

    require_permission("knowledge.use")
    if place not in (ASK, AGENT):
        raise InvalidRequest("place must be ask or agent")
    held = open_for(context, session, place, channel)
    kept = session_settings.changed(context, held["settings"], changes)
    records.set_settings(context.state, held["id"], kept)
    return settings(context, held["id"])


def _dollars(micros: Any) -> float:
    return round(int(micros or 0) / 1_000_000, 6)


def _summary(held: dict[str, Any], words: bool) -> dict[str, Any]:
    return {
        "id": held["id"],
        "person": held["principal"],
        "place": held["place"],
        "channel": held["channel"],
        "title": held["title"] if words else None,
        "started_at": held["created_at"],
        "last_at": held["updated_at"],
        "steps": int(held["steps"]),
        "actions": int(held["actions"]),
        "cost": _dollars(held["cost_micros"]),
    }


def listing(
    context: ServiceContext, everyone: bool = False, before: str | None = None, limit: int = 50
) -> dict[str, Any]:
    require_permission("security.manage" if everyone else "knowledge.use")
    who = person()
    rows = records.sessions(
        context.state,
        principal=None if everyone else who,
        viewer=who,
        before=before,
        limit=min(max(int(limit), 1), PAGE),
    )
    return {
        "sessions": [_summary(row, row["principal"] == who) for row in rows],
        "everyone": everyone,
        "next": rows[-1]["updated_at"] if len(rows) == min(max(int(limit), 1), PAGE) else None,
    }


def costs(
    context: ServiceContext, by: str = "day", days: int = 30, everyone: bool = False
) -> dict[str, Any]:
    require_permission("security.manage" if everyone else "knowledge.use")
    if by not in PERIODS:
        raise InvalidRequest("by must be day, week or month")
    who, days = person(), min(max(int(days), 1), 366)
    since = (datetime.now(UTC) - timedelta(days=days - 1)).date().isoformat()
    rows = records.costs(
        context.state,
        principal=None if everyone else who,
        viewer=who,
        by=by,
        since=since,
        limit=COST_ROWS,
    )
    return {
        "by": by,
        "days": days,
        "everyone": everyone,
        "rows": [
            {
                "starts": row["starts"],
                "person": row["principal"],
                "sessions": int(row["sessions"]),
                "changes": int(row["actions"]),
                "cost": _dollars(row["cost_micros"]),
            }
            for row in rows
        ],
        "cost": _dollars(sum(int(row["cost_micros"]) for row in rows)),
        "cut_short": len(rows) == COST_ROWS,
        "leaves_out": PRIVATE_LEFT_OUT if everyone else None,
    }


def _shown(step: dict[str, Any], words: dict[str, str] | None) -> dict[str, Any]:
    return {
        "id": step["id"],
        "at": step["started_at"],
        "finished_at": step["finished_at"],
        "kind": step["kind"],
        "action": step["action"],
        "level": step["level"],
        "right": step["needs"],
        "trigger": step["trigger"],
        "knowledge_base": step["kb_id"],
        "state": records.UNDONE if step["undone_by"] else step["state"],
        "approval": step["approval"],
        "cost": _dollars(step["cost_micros"]),
        "trace_id": step["trace_id"],
        "error": step["error"] if words is not None else None,
        "can_undo": bool(step["undo"]) and not step["undone_by"] and step["state"] == records.DONE,
        **(
            {
                "said": words.get("said", ""),
                "replied": words.get("replied", ""),
                "inputs": step["inputs"],
                "used": step["used"],
                "result": step["result"],
            }
            if words is not None
            else {}
        ),
    }


def read(context: ServiceContext, session: str, reason: str | None = None) -> dict[str, Any]:
    require_permission("knowledge.use")
    held, who = records.session(context.state, session), person()
    if held is None:
        raise SessionNotFound(session)
    own = held["principal"] in _names(context)
    if not own and not allowed("security.manage"):
        raise SessionNotFound(session)
    steps = [
        one
        for one in records.steps(context.state, session)
        if own or one["private_owner"] in (None, who)
    ]
    if not own and not steps:
        raise SessionNotFound(session)
    words: dict[str, dict[str, str]] | None = None
    said = " ".join((reason or "").split())
    if own:
        words = records.words(context.state, session)
    elif said:
        if not REASON[0] <= len(said) <= REASON[1]:
            raise ReasonNeeded()
        records.note_open(context.state, held, who, said)
        audit.record(
            context.state,
            "agent_session.opened",
            "agent_session",
            session,
            details={"owner": held["principal"], "reason": said},
        )
        words = records.words(context.state, session)
    closed = words is None
    shown = [_shown(one, None if closed else words.get(one["id"], {})) for one in steps]
    if own:
        for one, held_step in zip(shown, steps, strict=True):
            if run := manage_more.followed(context, held_step):
                one["run"] = run
    return {
        "id": session,
        "own": own,
        "person": held["principal"],
        "place": held["place"],
        "channel": held["channel"],
        "title": held["title"] if own or (not closed and _open_title(steps)) else None,
        "started_at": held["created_at"],
        "words": "hidden" if closed else "deleted" if held["words_deleted_at"] else "shown",
        "steps": shown,
        "opened_by": records.opens(context.state, session) if own else [],
    }


def opened(context: ServiceContext, session: str, reason: str) -> dict[str, Any]:
    require_permission("security.manage")
    if not (reason or "").strip():
        raise ReasonNeeded()
    return read(context, session, reason)


def _open_title(steps: list[dict[str, Any]]) -> bool:
    return not any(one["private_owner"] for one in steps)


def forget_words(context: ServiceContext, session: str) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = mine(context, session)
    gone = records.delete_words(context.state, held["id"])
    audit.record(context.state, "agent_session.words_deleted", "agent_session", held["id"])
    return {"id": held["id"], "deleted": gone, "kept": "What was done, when and by whom stays."}


def step_of(context: ServiceContext, step_id: str) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = records.step(context.state, step_id)
    if held is None or held["principal"] not in _names(context):
        raise StepNotFound(step_id)
    told = _shown(held, records.words(context.state, held["session_id"]).get(step_id, {}))
    told["session"] = held["session_id"]
    if run := manage_more.followed(context, held):
        told["run"] = run
    if added := held["result"].get("added"):
        told["added"] = agent_adding.progress(context, added)
        states = {one["state"] for one in told["added"]}
        told["settled"] = agent_adding.READING not in states
    return told


def undo(context: ServiceContext, step_id: str, channel: str = "api") -> dict[str, Any]:
    from pheasant.services import agent_undo, kb_scope

    held = records.step(context.state, step_id)
    if held is None or held["principal"] not in _names(context):
        raise StepNotFound(step_id)
    back = held["undo"]
    if not back or held["undone_by"] or held["state"] != records.DONE:
        raise StepSettled(bool(held["undone_by"]))
    with (
        kb_scope.bound(held["kb_id"]),
        agent_gate.step(
            context,
            held["session_id"],
            person(),
            agent_gate.UNDO,
            f"undo {held['action']}",
            needs=held["needs"],
            level=3,
            kb_id=held["kb_id"],
            inputs={"step": step_id},
            approval={"by": person(), "how": "pressed", "channel": channel},
        ) as step,
    ):
        if not records.claim_undo(context.state, step_id, person(), step.id):
            raise StepSettled(True)
        try:
            done = agent_undo.take_back(context, held)
        except BaseException:
            records.release_undo(context.state, step_id, step.id)
            raise
        step.result = done
    return {"done": True, "step": step.id, **done}


def export(
    context: ServiceContext, form: str, everyone: bool = False, limit: int = 1_000
) -> tuple[str, str]:
    if form not in ("jsonl", "csv", "prov"):
        raise InvalidRequest("format must be jsonl, csv or prov")
    rows: list[dict[str, Any]] = []
    before: str | None = None
    while len(rows) < limit:
        page = listing(context, everyone, before, PAGE)
        for one in page["sessions"]:
            told = read(context, one["id"])
            rows += [
                {"session": one["id"], "person": one["person"], "channel": one["channel"], **step}
                for step in told["steps"]
            ]
        before = page["next"]
        if before is None:
            break
    if form == "jsonl":
        return "\n".join(json.dumps(row, default=str) for row in rows), "application/x-ndjson"
    if form == "prov":
        return json.dumps(_prov(rows), default=str), "application/json"
    out = io.StringIO()
    names = (
        *("session", "person", "channel", "id", "at", "finished_at", "kind", "action", "level"),
        *("right", "trigger", "knowledge_base", "state", "cost", "trace_id"),
    )
    writer = csv.DictWriter(out, names, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue(), "text/csv"


def _prov(rows: list[dict[str, Any]]) -> dict[str, Any]:
    agent = "pheasant:agent"
    people = {f"pheasant:person/{row['person']}" for row in rows}
    return {
        "prefix": {"prov": "http://www.w3.org/ns/prov#", "pheasant": "urn:pheasant:"},
        "agent": {
            agent: {"prov:type": "prov:SoftwareAgent"},
            **{one: {"prov:type": "prov:Person"} for one in sorted(people)},
        },
        "activity": {
            f"pheasant:{row['id']}": {
                "prov:startTime": row["at"],
                "prov:endTime": row["finished_at"],
                "pheasant:action": row["action"],
                "pheasant:state": row["state"],
                "pheasant:session": row["session"],
            }
            for row in rows
        },
        "wasAssociatedWith": {
            f"_:w{n}": {"prov:activity": f"pheasant:{row['id']}", "prov:agent": agent}
            for n, row in enumerate(rows)
        },
        "actedOnBehalfOf": {
            f"_:d{n}": {"prov:delegate": agent, "prov:responsible": one}
            for n, one in enumerate(sorted(people))
        },
    }


def require_person(what: str) -> None:
    from pheasant.security.identity import ENTRA_SSO, LOCAL_SESSION, current_identity

    identity = current_identity()
    if identity is not None and identity.method not in (ENTRA_SSO, LOCAL_SESSION):
        raise NotPermitted(f"Only a signed-in person can {what}")
