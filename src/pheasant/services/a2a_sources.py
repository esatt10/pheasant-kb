from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.a2a import card_check
from pheasant.federation import a2a_agent, a2a_client, client
from pheasant.persistence import a2a_agents as store
from pheasant.persistence.a2a_store import iso
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.a2a_errors import (
    AgentAuthRequired,
    AgentCardQuarantined,
    AgentCardUnavailable,
    AgentInputRequired,
    AgentQuestionNotFound,
)
from pheasant.services.errors import InvalidRequest, LiveSourceUnavailable, ServiceError

logger = logging.getLogger(__name__)

CARD_SECONDS = 15.0
RECHECK = timedelta(hours=6)
DECISIONS = ("approve", "reject")


class AgentQuestionHeld(ServiceError):
    status, code = 422, "AGENT_QUESTION_HELD"


def refusal(source: Any, exc: client.LiveCallFailed) -> ServiceError:
    question = getattr(exc, "question", None)
    if question is not None:
        asked = AgentAuthRequired if question["kind"] == "auth_required" else AgentInputRequired
        return asked(question)
    if exc.outcome in ("auth_required", "not_connected"):
        return AgentAuthRequired(
            {
                "id": None,
                "source": source.name,
                "agent": source.name,
                "kind": "auth_required",
                "question": str(exc),
            }
        )
    if exc.outcome == "held":
        return AgentQuestionHeld(f"{source.name}: {exc}")
    if exc.outcome == "card_held":
        return AgentCardQuarantined(source.name, [])
    return LiveSourceUnavailable(source.name, str(exc))


def _judged(context: ServiceContext, card: dict[str, Any]) -> dict[str, Any]:
    from pheasant.assistant import card_judge
    from pheasant.assistant.answering import resolve_llm
    from pheasant.connections import environment as connection_environment

    try:
        llm = resolve_llm(context.config, None, connection_environment())
    except Exception:  # noqa: BLE001 - no model connected means no planner reads the card either
        llm = None
    if llm is None:
        return {"verdict": "none", "reason": "no model is connected to judge it", "judged": False}
    try:
        return card_judge.judge(llm, card)
    except Exception as exc:  # noqa: BLE001 - an unjudged card waits for a person
        logger.warning("the card judge failed: %s", type(exc).__name__)
        return {
            "verdict": "unavailable",
            "reason": "the judge could not be reached; check again or decide yourself",
            "judged": False,
        }


def examine(context: ServiceContext, fetched: dict[str, Any]) -> dict[str, Any]:
    card = fetched["card"]
    findings = card_check.check(card, fetched["url"], size=fetched["size"])
    judge: dict[str, Any] = {"verdict": "skipped", "judged": False}
    if not findings:
        signed = a2a_client.signature(card, fetched["url"], CARD_SECONDS)
        if signed.get("signed") and signed.get("valid") is False:
            findings.append(card_check.finding("signature", "its signature does not match"))
        judge = _judged(context, card)
        judge["signature"] = signed
        if judge["verdict"] in ("suspicious", "unavailable"):
            findings.append(card_check.finding("judge", judge["reason"] or "it reads as unsafe"))
    readable = isinstance(card, dict)
    return {
        "card_url": fetched["url"],
        "card_sha256": fetched["sha256"],
        "status": store.QUARANTINED if findings else store.TRUSTED,
        "agent_name": card_check.clean(card.get("name"), 200) if readable else None,
        "interface": card_check.chosen(card) if readable else None,
        "card": card if fetched["size"] <= card_check.MAX_BYTES and readable else {},
        "findings": findings,
        "judge": judge,
    }


def _fetch(source: Any, timeout: float = CARD_SECONDS) -> dict[str, Any]:
    try:
        return a2a_client.fetch_card(client.endpoint_of(source), a2a_agent.headers(source), timeout)
    except client.LiveCallFailed as exc:
        raise AgentCardUnavailable(f"{source.name}: {exc}") from exc


def probe(source: Any, timeout: float) -> dict[str, Any]:
    fetched = _fetch(source, timeout)
    readable = isinstance(fetched["card"], dict)
    return {
        "adapter": "a2a",
        "reachable": True,
        "search_tool": a2a_agent.TOOL,
        "tools": [],
        "interface": card_check.chosen(fetched["card"]) if readable else None,
    }


def admit(context: ServiceContext, kb_id: str, source: Any) -> dict[str, Any]:
    fetched = _fetch(source)
    held = store.card(context.state, source.name)
    if held is not None and held["card_sha256"] == fetched["sha256"] and held["decided_by"]:
        store.touch_card(context.state, source.name)
        row = held
    else:
        row = {"source_name": source.name, "kb_id": kb_id, **examine(context, fetched)}
        store.save_card(context.state, row)
    trusted = row["status"] == store.TRUSTED
    about = card_check.clean((row["card"] or {}).get("description"), 500) if trusted else None
    return {**row, "about": about}


def _is_agent(source: Any) -> bool:
    return client.adapter_of(source) == "a2a"


def _agent(context: ServiceContext, kb_id: str, name: str) -> Any:
    from pheasant.services import live_sources

    source = live_sources._find(context, kb_id, name)
    if not _is_agent(source):
        raise InvalidRequest(f"{name} is not an agent")
    return source


def card_state(
    context: ServiceContext, source: Any, *, whole: bool = False
) -> dict[str, Any] | None:
    row = store.card(context.state, source.name)
    if row is None:
        return None
    held = row["status"] == store.QUARANTINED
    judge = row["judge"] or {}
    shown: dict[str, Any] = {
        "status": row["status"],
        "name": row["agent_name"] if not held else None,
        "card_url": row["card_url"],
        "findings": [
            {"check": item["check"], "detail": card_check.clean(item["detail"], 300)}
            for item in row["findings"] or []
        ],
        "judged": bool(judge.get("judged")),
        "signed": bool((judge.get("signature") or {}).get("valid")),
        "decided_by": row["decided_by"],
        "checked_at": row["checked_at"],
    }
    card = row["card"] or {}
    if not held:
        shown["skills"] = [
            {
                "name": card_check.clean(skill.get("name"), 200),
                "description": card_check.clean(skill.get("description"), 500),
            }
            for skill in card.get("skills") or []
            if isinstance(skill, dict)
        ][:20]
    if whole:
        shown["card"] = card
        shown["judge"] = judge
    return shown


def listed(context: ServiceContext, knowledge_base: str | None = None) -> list[dict[str, Any]]:
    from pheasant.federation import audit
    from pheasant.services import live_sources

    kb_id = context.knowledge_base(knowledge_base)
    rows = []
    for source in live_sources.sources(context, kb_id):
        if _is_agent(source):
            row = live_sources.brief(context, source)
            row["calls"] = audit.summary(context.state, kb_id, source.name)
            rows.append(row)
    return rows


def questions(context: ServiceContext, knowledge_base: str | None = None) -> list[dict[str, Any]]:
    from pheasant.services import live_sources

    kb_id = context.knowledge_base(knowledge_base)
    held = {s.name: s for s in live_sources.sources(context, kb_id) if _is_agent(s)}
    return [
        a2a_agent.as_question(held[row["source_name"]], row)
        for row in store.waiting(context.state, kb_id, a2a_agent.caller())
        if row["source_name"] in held
    ]


def add(
    context: ServiceContext,
    *,
    name: str,
    address: str,
    knowledge_base: str | None = None,
    key: str | None = None,
    connection: str | None = None,
    description: str | None = None,
    mode: str = "keep_cited",
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from pheasant.services import live_sources

    return live_sources.register(
        context,
        name=name,
        endpoint=str(address or "").strip(),
        kb_id=knowledge_base,
        key=key,
        connection=connection,
        description=description,
        live={**(options or {}), "adapter": "a2a", "mode": mode},
    )


def remove(
    context: ServiceContext, name: str, remove_source: Any, knowledge_base: str | None = None
) -> dict[str, Any]:
    from pheasant.services import live_sources, pack_follow

    require_permission("sources.manage")
    kb_id = context.knowledge_base(knowledge_base)
    source = _agent(context, kb_id, name)
    pack_follow.require_editable(context, kb_id)
    found = remove_source(source.name) or {}
    store.forget(context.state, source.name)
    context.config.sources[:] = [s for s in context.config.sources if s.name != source.name]
    live_sources.invalidate()
    return {"name": name, "status": found.get("status") or "removed"}


def review(
    context: ServiceContext,
    name: str,
    decision: str | None = None,
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    from pheasant.services import audit, live_sources

    require_permission("sources.manage")
    kb_id = context.knowledge_base(knowledge_base)
    source = _agent(context, kb_id, name)
    if decision is None:
        shown = card_state(context, source, whole=True)
        return {**live_sources.brief(context, source), "agent": shown}
    if decision not in (*DECISIONS, "recheck"):
        raise InvalidRequest("decision is approve, reject or recheck")
    if decision == "recheck":
        fetched = _fetch(source)
        checked = examine(context, fetched)
        store.save_card(context.state, {"source_name": source.name, "kb_id": kb_id, **checked})
        return live_sources.brief(context, source)
    row = store.card(context.state, source.name)
    if row is None:
        raise InvalidRequest(f"{name} has no card to decide on")
    if decision == "approve" and not row["interface"]:
        raise InvalidRequest(f"{name}'s card names no address pheasant can call")
    actor = a2a_agent.caller()
    row["status"] = store.TRUSTED if decision == "approve" else store.QUARANTINED
    row["decided_by"] = actor
    store.save_card(context.state, row)
    audit.record(
        context.state,
        f"agent_card.{'approved' if decision == 'approve' else 'rejected'}",
        "source",
        source.name,
        knowledge_base=kb_id,
        details={"findings": len(row["findings"] or [])},
    )
    return live_sources.brief(context, source)


def _answer(source: Any, row: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": source.name,
        "agent": row["agent_name"],
        "item_id": row["item_id"],
        "question": row["question"],
        "answer": row["content"],
        "answered_at": row["replied_at"],
    }


def ask(
    context: ServiceContext, name: str, question: str, knowledge_base: str | None = None
) -> dict[str, Any]:
    require_permission("knowledge.use")
    kb_id = context.knowledge_base(knowledge_base)
    source = _agent(context, kb_id, name)
    return _run(
        context,
        source,
        "ask",
        question,
        lambda seconds: a2a_agent.ask(context.state, kb_id, source, question, seconds),
    )


def reply(
    context: ServiceContext, question_id: str, text: str, knowledge_base: str | None = None
) -> dict[str, Any]:
    from pheasant.services import live_sources

    require_permission("knowledge.use")
    kb_id = context.knowledge_base(knowledge_base)
    waiting = store.waiting(context.state, kb_id, a2a_agent.caller())
    row = next((item for item in waiting if item["item_id"] == question_id), None)
    if row is None:
        raise AgentQuestionNotFound(str(question_id)[:80])
    source = live_sources._find(context, kb_id, row["source_name"])
    return _run(
        context,
        source,
        "reply",
        text,
        lambda seconds: a2a_agent.proceed(context.state, kb_id, source, row, text, seconds),
    )


def _run(context: ServiceContext, source: Any, action: str, text: str, call: Any) -> dict[str, Any]:
    import time

    from pheasant.federation import audit, telemetry
    from pheasant.services import live_sources
    from pheasant.services.errors import LiveSourcesOff
    from pheasant.telemetry.spans import span

    current = live_sources.settings(context)
    if not current.enabled:
        raise LiveSourcesOff()
    seconds = client.timeout_of(source, current.timeout_seconds, patient=True)
    started = time.monotonic()
    outcome, error = "ok", None
    attributes = {"pheasant.live.source": source.name, "pheasant.live.adapter": "a2a"}
    with span("pheasant.live.call", kind="CLIENT", attributes=attributes):
        trace_id, span_id = telemetry.ids()
        try:
            a2a_agent.sendable(source, text)
            return _answer(source, call(seconds))
        except client.LiveCallFailed as exc:
            outcome, error = exc.outcome, str(exc)
            raise refusal(source, exc) from exc
        finally:
            took = time.monotonic() - started
            telemetry.record(source.name, outcome, took)
            audit.record(
                context.state,
                context.config,
                source=source.name,
                action=action,
                tool=a2a_agent.TOOL,
                outcome=outcome,
                results=1 if outcome == "ok" else 0,
                duration_ms=took * 1000,
                error=error,
                query=text,
                trace_id=trace_id,
                span_id=span_id,
            )


def beat(context: ServiceContext) -> None:
    from pheasant.services import live_sources

    before = iso(datetime.now(UTC) - RECHECK)
    known = {source.name: source for source in live_sources._all_sources(context)}
    for row in store.cards_before(context.state, before):
        source = known.get(row["source_name"])
        if source is None or not _is_agent(source):
            store.touch_card(context.state, row["source_name"])
            continue
        try:
            fetched = _fetch(source)
            if fetched["sha256"] == row["card_sha256"]:
                store.touch_card(context.state, source.name)
                continue
            checked = examine(context, fetched)
            store.save_card(
                context.state,
                {"source_name": source.name, "kb_id": row["kb_id"], **checked},
            )
        except AgentCardUnavailable:
            store.touch_card(context.state, source.name)
        except Exception:  # noqa: BLE001 - one agent's card never stops the others
            logger.warning("could not check the card of %s", source.name, exc_info=True)
            store.touch_card(context.state, source.name)
    store.prune_replies(context.state, 30)
