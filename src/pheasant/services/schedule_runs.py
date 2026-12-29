from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import change_events, run_store, workspace_scope
from pheasant.persistence import schedules as store
from pheasant.persistence.run_store import Offer
from pheasant.services import (
    ServiceContext,
    acting,
    agent_settings,
    briefs,
    kb_scope,
    prepared,
    run_engine,
    schedule_places,
    schedule_steps,
    schedule_wakes,
    watch_notices,
    watch_recheck,
    workspace_agent,
)
from pheasant.services.schedules import ASK_AFTER, trigger_id

logger = logging.getLogger(__name__)

KIND = "schedule"
FAST = "schedule_steps"
LOST = "You no longer have access to what it reads."
LOST_AGENT = "No Admin answers for the Workspace agent, or workspace schedules are off."
POST = "schedule_post"
BRIEF_CHARS = 3_000
NOT_RUN = {
    "off": "Not run: work that runs by itself is switched off.",
    "digest": "Not run: it was paused, or a spending limit was reached.",
    "own_change": "Not run: schedules had already started each other as often as they may.",
}
TO_RUN = {
    "stopped": store.SKIPPED,
    "counted": store.COUNTED,
    "set_aside": store.FAILED,
}


def tick(context: ServiceContext, now: datetime | None = None) -> dict[str, int]:
    if not context.config.agents.schedules_enabled:
        return {}
    store.end_old(context.state, agent_settings.rules(context).schedule_days, now)
    schedule_wakes.look(context, now)
    workspace_agent.look(context, now)
    due = store.take_due(context.state, now, configured=context.config.knowledge_base_id)
    offered = _offer_waiting(context)
    ended = _settle(context)
    return {"due": due, "offered": offered, "ended": ended}


def _offer_waiting(context: ServiceContext) -> int:
    waiting = store.unoffered(context.state)
    if not waiting:
        return 0
    room = _room(context, sorted({run["owner"] for run in waiting}))
    offers: dict[str, Offer] = {}
    for run in waiting:
        kind = FAST if run["steps"] else KIND
        if room[run["owner"], kind] <= 0:
            continue
        room[run["owner"], kind] -= 1
        offers[run["id"]] = Offer(
            trigger_id=trigger_id(run["schedule_id"]),
            kind=kind,
            principal=run["owner"],
            item_id=run["schedule_id"],
            version=run["due_at"],
            title=run["task"][:200],
            payload={"run": run["id"], "kb": run["kb_id"]},
            joins=False,
            counts_hourly=kind == KIND,
            cause=change_events.carried(run["woken"].get("cause")),
        )
    outcomes: dict[str, str] = {}
    run_engine.offer(context, list(offers.values()), outcomes=outcomes)
    taken = {
        run_id: offer.key
        for run_id, offer in offers.items()
        if outcomes.get(offer.key) in ("queued", "counted", "duplicate")
    }
    store.mark_offered(context.state, taken)
    for run_id, offer in offers.items():
        if run_id not in taken:
            store.set_run(
                context.state,
                run_id,
                state=store.SKIPPED,
                error=NOT_RUN.get(outcomes.get(offer.key, ""), NOT_RUN["off"]),
                finished_at=store.stamp(),
            )
    return len(taken)


def _room(context: ServiceContext, owners: list[str]) -> dict[tuple[str, str], int]:
    rules = agent_settings.rules(context)
    most = {KIND: rules.jobs_per_person_per_hour, FAST: rules.code_runs_per_person_per_hour}
    since = run_store.stamp(datetime.now(UTC) - timedelta(hours=1))
    with workspace_scope.pool():
        rows = context.state.rows(
            "SELECT principal, kind, COUNT(*) AS n FROM run_jobs WHERE kind = ANY(?::text[]) "
            "AND created_at>? AND principal = ANY(?::text[]) GROUP BY principal, kind",
            (list(most), since, owners),
        )
    whole = {**most, KIND: rules.jobs_per_workspace_per_hour}
    used = {(str(row["principal"]), str(row["kind"])): int(row["n"]) for row in rows}
    return {
        (owner, kind): limit - used.get((owner, kind), 0)
        for owner in owners
        for kind, limit in (whole if workspace_agent.is_agent(owner) else most).items()
    }


def _settle(context: ServiceContext) -> int:
    ended = 0
    for run in store.ended_elsewhere(context.state):
        ended += store.set_run(
            context.state,
            run["id"],
            state=TO_RUN[run["job"]],
            error=run["error"],
            finished_at=store.stamp(),
        )
        if run["trigger"] == run_store.PAUSED:
            _pause(context, run["schedule_id"], "failures")
    return ended


def _pause(context: ServiceContext, schedule_id: str, reason: str) -> None:
    store.pause(context.state, schedule_id, reason)


def run(context: ServiceContext, work: Any) -> Any:
    claim = work.claim
    kb_id = str(claim.payload["kb"])
    saved = store.saved_identity(context.state, claim.item_id, claim.principal)
    try:
        with (
            kb_scope.bound_owner(context.state, kb_id),
            acting.as_person(context, claim.principal, saved),
        ):
            finish = _run(context, work)
    except acting.AccessLost:
        if workspace_agent.is_agent(claim.principal):
            _pause(context, claim.item_id, workspace_agent.UNANSWERED)
        else:
            _pause(context, claim.item_id, "access_lost")
            watch_notices.pause_principal(context, claim.principal)
        store.set_run(
            context.state,
            claim.payload["run"],
            state=store.FAILED,
            error=LOST_AGENT if workspace_agent.is_agent(claim.principal) else LOST,
            finished_at=store.stamp(),
        )
        return lambda: {"stopped": "access_lost"}

    def save() -> dict[str, Any]:
        with kb_scope.bound_owner(context.state, kb_id):
            return finish()

    return save


def _run(context: ServiceContext, work: Any) -> Any:
    from pheasant.services import assistant
    from pheasant.telemetry import usage as metering

    claim, state = work.claim, context.state
    run_id, who = str(claim.payload["run"]), acting.asserted(claim.principal)
    held = store.one(state, claim.item_id, claim.principal, context.knowledge_base())
    if held is None:
        return lambda: {"nothing": "the task was deleted"}
    store.set_run(state, run_id, state=store.RUNNING, started_at=store.stamp())
    if held["steps"]:
        did = schedule_steps.run(context, work, held, run_id)
        result = {"answer": schedule_steps.says(did), **did}
        return lambda: _keep(context, held, run_id, store.DONE, result, "", [])
    seen = watch_recheck.evidence(context, held["task"], who, held["sources"])
    mark = watch_recheck.fingerprint(seen)
    if mark == held["fingerprint"]:
        return lambda: _keep(context, held, run_id, store.NOTHING_NEW, {}, mark, seen)
    work.check()
    last = store.last_answer(state, held["id"])
    history = _known(context, held["task"], who, last)
    with metering.channel("schedules"):
        found = assistant.answer(
            context,
            assistant.AnswerRequest(
                question=held["task"],
                principal=who,
                artifacts="exclude",
                source_names=list(held["sources"]) or None,
                history=history,
                save=False,
                visual="none",
                channel="internal",
                reuse="off",
            ),
        )
    work.check()
    result = {
        "answer": str(found.get("answer") or "")[:20_000],
        "citations": [
            {
                key: cite.get(key)
                for key in ("index", "source_id", "relative_path", "title", "url", "chunk_id")
            }
            for cite in found.get("citations") or []
        ],
        "changed": watch_recheck._document_changes(held["evidence"], seen)
        if held["evidence"]
        else {},
    }
    return lambda: _keep(context, held, run_id, store.DONE, result, mark, seen)


def _known(
    context: ServiceContext, task: str, who: str | None, last: dict[str, Any]
) -> list[dict[str, Any]]:
    brief = briefs.build(context, briefs.BriefRequest(task, principal=who, max_tokens=700))
    parts = []
    if last.get("answer"):
        parts.append(f"The last result was:\n{str(last['answer'])[:BRIEF_CHARS]}")
    if brief["text"]:
        parts.append(f"Already known here:\n{brief['text'][:BRIEF_CHARS]}")
    return [{"question": task, "answer": "\n\n".join(parts)}] if parts else []


def _keep(
    context: ServiceContext,
    held: dict[str, Any],
    run_id: str,
    outcome: str,
    result: dict[str, Any],
    mark: str,
    seen: list[dict[str, Any]],
) -> dict[str, Any]:
    import json

    state, done = context.state, outcome == store.DONE
    if done and held["place"]:
        put = prepared.put(
            context,
            prepared.Prepared(
                person=held["owner"],
                kind=POST,
                subject=held["id"],
                subject_version=run_id,
                title=f"Post to {held['place']['label']}: {held['task'][:120]}",
                summary="Read it first. It is posted only when you say so, exactly as shown.",
                why="You asked for this task to be posted, and it asks you each time.",
                request={"text": result["answer"], "place": held["place"], "run": run_id},
                sources=[
                    {"source": c["source_id"], "path": c["relative_path"]}
                    for c in result["citations"]
                    if c.get("source_id") and c.get("relative_path")
                ],
            ),
            asked=True,
        )
        result = {**result, "post": put["item"]}
    store.set_run(state, run_id, state=outcome, result=result, finished_at=store.stamp())
    state.conn.execute(
        "UPDATE schedules SET fingerprint=?, evidence_json=?, unopened=unopened+?, "
        "asked_at=CASE WHEN asked_at IS NULL AND unopened+?>=? THEN 'now' ELSE asked_at END "
        "WHERE id=?",
        (mark, json.dumps(seen), int(done), int(done), ASK_AFTER, held["id"]),
    )
    if done:
        change_events.record(
            state,
            change_events.DUE,
            held["id"],
            version=run_id,
            kb_id=held["kb_id"],
            payload={"person": held["owner"]},
        )
    return {"run": run_id, "state": outcome}


def _post(
    context: ServiceContext, _held: dict[str, Any], request: dict[str, Any], who: str
) -> None:
    schedule_places.post(context, who, request["place"], str(request["text"]))


def _newest(context: ServiceContext, held: dict[str, Any]) -> bool | None:
    rows = context.state.rows("SELECT 1 AS one FROM schedules WHERE id=?", (held["subject"],))
    return True if rows else None


for _kind in (KIND, FAST):
    run_engine.SAVED_IDENTITY[_kind] = lambda context, claim: store.saved_identity(
        context.state, claim.item_id, claim.principal
    )
prepared.ACTIONS[POST] = prepared.Action(_post, _newest, schedule_places.unclear)
