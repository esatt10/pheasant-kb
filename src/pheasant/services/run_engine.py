from __future__ import annotations

import logging
import socket
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import change_events, run_store, spend_book, workspace_scope
from pheasant.persistence.change_events import Cause, caused_by
from pheasant.persistence.heartbeat import Heartbeat
from pheasant.persistence.run_store import Claim, Offer
from pheasant.services import ServiceContext, acting, agent_settings, watch_notices
from pheasant.telemetry import run_scope
from pheasant.telemetry.run_scope import RunScope, WorkStopped

logger = logging.getLogger(__name__)

READER = "agents"
DOCUMENTS = (change_events.ADDED, change_events.CHANGED, change_events.REMOVED)
WORK_SOURCES = frozenset({"artifacts", "artifact-records"})
AGAIN = frozenset({"paused"})
SAVED_IDENTITY: dict[str, Any] = {}


@dataclass(frozen=True)
class Work:
    claim: Claim
    scope: RunScope
    agent: str

    def check(self) -> None:
        self.scope.check()


Save = Callable[[], dict[str, Any] | None]
Handler = Callable[[ServiceContext, Work], Save]
Interested = Callable[[Sequence[dict[str, Any]]], Iterable[Offer]]


def _tell(context: ServiceContext) -> run_store.Told:
    def tell(principal: str, trigger_id: str, reason: str) -> None:
        watch_notices.about_agents(context, principal, trigger_id, reason)

    return tell


def _full(context: ServiceContext, current: Any, people: Iterable[str]) -> dict[str, str]:
    buckets = {who: agent_settings.shared_buckets(context, current, who) for who in people}
    keys = sorted({bucket.key for group in buckets.values() for bucket in group})
    used = spend_book.used(context.state, keys)
    full = {}
    for who, group in buckets.items():
        for bucket in group:
            held = used.get(bucket.key)
            if held and held["spent"] + held["reserved"] >= (bucket.limit_micros or 0):
                full[who] = "budget"
    return full


def switched_on(context: ServiceContext) -> bool:
    return bool(context.config.agents.enabled or context.config.agents.schedules_enabled)


def offer(
    context: ServiceContext,
    offers: Sequence[Offer],
    *,
    reader: str = "",
    events: Sequence[str] = (),
    outcomes: dict[str, str] | None = None,
) -> dict[str, int]:
    if not switched_on(context):
        return {"off": len(offers)}
    current = agent_settings.rules(context)
    return run_store.offer_all(
        context.state,
        context.config.knowledge_base_id,
        current,
        offers,
        reader=reader,
        events=events,
        full=_full(context, current, {item.principal for item in offers}),
        outcomes=outcomes,
    )


def _large_syncs(context: ServiceContext, events: Sequence[dict[str, Any]], most: int) -> set[str]:
    syncs = sorted({str(event["sync_event"]) for event in events if event.get("sync_event")})
    if not syncs:
        return set()
    with workspace_scope.pool():
        rows = context.state.rows(
            "SELECT sync_event FROM change_events WHERE sync_event = ANY(?::text[]) "
            "GROUP BY sync_event HAVING COUNT(*) > ?",
            (syncs, most),
        )
    return {str(row["sync_event"]) for row in rows}


def read_changes(
    context: ServiceContext, interested: Interested, *, reader: str = READER, limit: int = 500
) -> dict[str, int]:
    if not context.config.agents.enabled:
        return {}
    with workspace_scope.pool():
        events = change_events.waiting(context.state, reader, limit=limit, announced=True)
    if not events:
        return {}
    try:
        return _decide(context, interested, reader, events)
    except Exception as exc:  # noqa: BLE001 - tried again later, then set aside
        logger.warning("%d change(s) could not be decided: %s", len(events), exc)
        with workspace_scope.pool():
            aside = change_events.postpone(
                context.state, reader, [str(event["id"]) for event in events], str(exc)
            )
        return {"postponed": len(events) - len(aside), "set_aside": len(aside)}


def _decide(
    context: ServiceContext,
    interested: Interested,
    reader: str,
    events: Sequence[dict[str, Any]],
) -> dict[str, int]:
    current = agent_settings.rules(context)
    large = _large_syncs(context, events, current.max_documents_per_sync)
    old = run_store.stamp(datetime.now(UTC) - timedelta(hours=current.max_event_age_hours))
    by_id = {str(event["id"]): event for event in events}
    offers = []
    for item in interested([event for event in events if _wakes(event)]):
        event = by_id.get(item.change, {})
        cause = event.get("cause") or None
        reason = item.digest_reason
        if event and str(event["recorded_at"]) < old:
            reason = "old"
        elif str(event.get("sync_event")) in large:
            reason = "large_sync"
        offers.append(
            replace(item, digest_reason=reason, cause=Cause(**cause) if cause else item.cause)
        )
    return offer(context, offers, reader=reader, events=list(by_id))


def _wakes(event: dict[str, Any]) -> bool:
    if event["kind"] in DOCUMENTS and event.get("source_id") in WORK_SOURCES:
        return False
    return not (event.get("cause") or {}).get("agent")


class Worker:
    def __init__(
        self,
        context: ServiceContext,
        handlers: Mapping[str, Handler],
        *,
        agent: str = "always-on",
        owner: str | None = None,
    ) -> None:
        self.context = context
        self.handlers = dict(handlers)
        self.agent = agent
        self.owner = owner or f"{socket.gethostname()}:{uuid.uuid4().hex[:12]}"

    def run_once(self) -> str | None:
        context = self.context
        if not switched_on(context):
            return None
        current = agent_settings.rules(context)
        kb_id = context.config.knowledge_base_id
        claim = run_store.claim(
            context.state,
            kb_id,
            current,
            self.owner,
            kinds=tuple(self.handlers),
            tell=_tell(context),
        )
        if claim is None:
            return None
        scope = RunScope(
            claim.id,
            agent_settings.buckets(context, current, claim.kind, claim.id, claim.principal),
            self._verifier(claim, kb_id, current),
        )
        beat = Heartbeat(
            context.state,
            f"run-{claim.id[-6:]}",
            lambda writer: self._beat(writer, claim, scope),
            max(0.2, current.claim_seconds / 4),
        ).start()
        self._audit(claim, "started")
        try:
            outcome = self._work(claim, scope, current)
            self._audit(claim, outcome)
            return outcome
        finally:
            beat.stop()
            self._notice_budget(claim, current)

    def _verifier(self, claim: Claim, kb_id: str, current: Any) -> Callable[[Any], None]:
        access = acting.Access(self.context, claim.principal, self._saved(claim))

        def verify(state: Any) -> None:
            run_store.verify(state, kb_id, claim, current)
            if not access.still_here():
                raise WorkStopped("access_lost", f"{claim.principal} no longer has access here")

        return verify

    def _saved(self, claim: Claim) -> dict[str, Any]:
        found = SAVED_IDENTITY.get(claim.kind)
        return found(self.context, claim) if found is not None else {}

    def _audit(self, claim: Claim, outcome: str) -> None:
        note(
            self.context,
            "agent.job",
            claim.id,
            claim.principal,
            {"agent": self.agent, "work": claim.kind, "item": claim.item_id, "outcome": outcome},
        )

    @staticmethod
    def _beat(writer: Any, claim: Claim, scope: RunScope) -> bool:
        if run_store.beat(writer, claim):
            return True
        scope.stop("stale", "another worker holds this job now")
        return False

    def _work(self, claim: Claim, scope: RunScope, current: Any) -> str:
        context, state = self.context, self.context.state
        cause = replace(claim.cause or Cause(claim.id), agent=self.agent)
        try:
            with (
                run_scope.bind(scope),
                caused_by(cause),
                acting.for_job(context, claim.principal, self._saved(claim)),
            ):
                save = self.handlers[claim.kind](context, Work(claim, scope, self.agent))
                scope.check()
                run_store.complete(state, context.config.knowledge_base_id, claim, current, save)
            return run_store.DONE
        except WorkStopped as stopped:
            return self._stopped(claim, stopped, current)
        except Exception as exc:  # noqa: BLE001 - tried again, then set aside
            if scope.stopped is not None:
                return self._stopped(claim, scope.stopped, current)
            logger.warning("job %s failed: %s", claim.id, exc)
            return self._failed(claim, f"{type(exc).__name__}: {exc}", current)

    def _failed(self, claim: Claim, error: str, current: Any) -> str:
        return run_store.fail(self.context.state, claim, current, error, tell=_tell(self.context))

    def _stopped(self, claim: Claim, stopped: WorkStopped, current: Any) -> str:
        if stopped.reason == "stale":
            return "stale"
        if stopped.reason == "too_long":
            return self._failed(claim, str(stopped), current)
        again = stopped.reason in AGAIN
        run_store.stop(self.context.state, claim, str(stopped), again=again)
        return stopped.reason

    def _notice_budget(self, claim: Claim, current: Any) -> None:
        try:
            buckets = agent_settings.shared_buckets(self.context, current, claim.principal)
            used = spend_book.used(self.context.state, [bucket.key for bucket in buckets])
            for bucket in buckets:
                held = used.get(bucket.key)
                share = (
                    (held["spent"] + held["reserved"]) / bucket.limit_micros
                    if held and bucket.limit_micros
                    else 0.0
                )
                if share >= current.notice_share:
                    watch_notices.about_agents(
                        self.context, claim.principal, bucket.key, "budget_most", once=True
                    )
        except Exception:  # noqa: BLE001 - a notice never fails the work it is about
            logger.warning("a budget notice could not be written", exc_info=True)


def note(
    context: ServiceContext, action: str, entity: str, person: str, details: dict[str, Any]
) -> None:
    from pheasant.services import audit

    try:
        audit.record(
            context.state,
            action,
            "agent_work",
            entity,
            knowledge_base=context.config.knowledge_base_id,
            details={**details, "for": person},
            actor=person,
        )
    except Exception:  # noqa: BLE001 - the work itself is already recorded
        logger.warning("an audit row could not be written", exc_info=True)


def approve(
    context: ServiceContext,
    item_id: str,
    seen_version: str,
    request: dict[str, Any],
    approved_by: str,
    current_version: Callable[[], str | None],
    send: Callable[[dict[str, Any]], None],
    *,
    unclear: Callable[[BaseException], bool] = lambda _error: True,
) -> dict[str, Any]:
    kb_id, state = context.config.knowledge_base_id, context.state
    row, fresh = run_store.approve(
        state, kb_id, item_id, seen_version, request, approved_by, current_version
    )
    if not fresh:
        return {"state": row["state"], "already": True, "error": row["error"]}
    try:
        send(request)
    except Exception as exc:  # noqa: BLE001 - kept where the person can see it
        outcome = run_store.NOT_SURE if unclear(exc) else "failed"
        run_store.finish_send(state, str(row["id"]), outcome, str(exc))
        return {"state": outcome, "already": False, "error": str(exc)}
    run_store.finish_send(state, str(row["id"]), "sent")
    return {"state": "sent", "already": False, "error": None}
