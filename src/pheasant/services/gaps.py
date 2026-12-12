"""The knowledge gaps queue as operations, one implementation for both surfaces.

``list_gaps`` / ``describe_gap`` read the queue, ``update_gap`` works it (assign,
add a source, write a record, accept an alias, mark a fix applied, reject with
a reason, reopen), ``recheck_gap`` asks a gap's question again now, and
``mark_unanswered`` is a person saying an answer did not answer. The domain is
:mod:`pheasant.artifacts.gaps`; this module adds permissions and what each
caller may see.

**What a caller sees** (the proposal's KR6). A gap whose cause is
``not_visible`` exists because a document the asker cannot read holds the
answer. Saying so to anyone but an Admin would tell them a document exists
that they may not see, so to everyone else such a gap reads as ``missing``
with no detail. Where ACLs are enforced, a non-admin sees no cause detail at
all (a weak answer's detail names documents found by a search that read
everything), and nobody but an Admin sees who asked.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from pheasant.artifacts import gap_recheck
from pheasant.artifacts import gaps as domain
from pheasant.persistence import gap_store
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.identity import effective_principal
from pheasant.services import ServiceContext
from pheasant.services.errors import GapNotFound, InvalidRequest, KnowledgeGapsDisabled

ACTIONS = (
    "assign",
    "add_source",
    "write_record",
    "accept_alias",
    "fix_applied",
    "reject",
    "reopen",
)
SORTS = ("demand", "recent", "oldest")
#: The tag a record written to fill a gap carries, so it can be found later.
RECORD_TAG = "knowledge-gap"


def _admin() -> bool:
    return allowed("security.manage")


def _off_reason(config: Any) -> str | None:
    if not domain.settings(config).enabled:
        return "The knowledge gaps queue is off (memory.gaps.enabled)."
    if not domain.ledger_on(config):
        return (
            "The knowledge gaps queue reads the interaction ledger, which is off "
            "(observability.interactions.enabled)."
        )
    return None


def _require_on(config: Any) -> None:
    reason = _off_reason(config)
    if reason:
        raise KnowledgeGapsDisabled(reason)


def _view(context: ServiceContext, gap: dict[str, Any], demand: dict[str, Any]) -> dict[str, Any]:
    cause = gap["cause"]
    admin = _admin()
    if cause == "not_visible" and not admin:
        cause = "missing"
    window = demand.get(gap["id"]) or {}
    return {
        "id": gap["id"],
        "question": gap["question"],
        "status": gap["status"],
        "cause": cause,
        "owner": gap.get("owner"),
        "demand": {
            "asks": int(window.get("asks") or 0),
            "sessions": int(window.get("sessions") or 0),
            "surfaces": dict(window.get("surfaces") or {}),
            "signals": dict(window.get("signals") or {}),
            "last_asked": window.get("last_asked"),
        },
        "first_seen": gap["first_seen"],
        "last_seen": gap["last_seen"],
        "resolution": gap.get("resolution"),
        "recheck_count": int(gap.get("recheck_count") or 0),
        "last_rechecked_at": gap.get("last_rechecked_at"),
    }


def _detail(context: ServiceContext, gap: dict[str, Any]) -> dict[str, Any]:
    if _admin():
        return dict(gap.get("cause_detail") or {})
    if gap["cause"] == "not_visible":
        return {}
    if bool(getattr(context.config.security, "acl_enforced", False)):
        return {}
    return dict(gap.get("cause_detail") or {})


def _demand(context: ServiceContext, kb: str) -> dict[str, dict[str, Any]]:
    since = domain._window_start(context.config, domain.utc_now())
    return gap_store.demand(context.state, kb, since)


def _load(context: ServiceContext, kb: str, gap_id: str) -> dict[str, Any]:
    gap = gap_store.get(context.state, kb, str(gap_id or ""))
    if gap is None:
        raise GapNotFound(str(gap_id))
    return gap


@dataclass(frozen=True)
class GapQuery:
    status: str | None = None
    cause: str | None = None
    sort: str = "demand"
    limit: int = 50
    offset: int = 0
    knowledge_base: str | None = None


def list_gaps(context: ServiceContext, request: GapQuery) -> dict[str, Any]:
    """The queue, asked-most first by default, with counts by status and cause."""

    require_permission("knowledge.use")
    kb = context.knowledge_base(request.knowledge_base)
    reason = _off_reason(context.config)
    base: dict[str, Any] = {
        "knowledge_base": kb,
        "enabled": reason is None,
        "reason": reason,
        "window_days": int(domain.settings(context.config).window_days),
    }
    if request.status and request.status not in domain.STATUSES:
        raise InvalidRequest(f"status must be one of {', '.join(domain.STATUSES)}")
    if request.cause and request.cause not in domain.CAUSES:
        raise InvalidRequest(f"cause must be one of {', '.join(domain.CAUSES)}")
    if request.sort not in SORTS:
        raise InvalidRequest(f"sort must be one of {', '.join(SORTS)}")
    demand = _demand(context, kb)
    every = [_view(context, gap, demand) for gap in gap_store.live(context.state, kb)]
    counts = {status: 0 for status in domain.STATUSES}
    causes: dict[str, int] = {}
    for item in every:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
        if item["status"] in domain.WORKING:
            causes[item["cause"]] = causes.get(item["cause"], 0) + 1
    chosen = [
        item
        for item in every
        if (request.status is None and item["status"] in domain.WORKING)
        or item["status"] == request.status
    ]
    if request.cause:
        chosen = [item for item in chosen if item["cause"] == request.cause]
    if request.sort == "demand":
        chosen.sort(key=lambda g: (-g["demand"]["asks"], -g["demand"]["sessions"], g["id"]))
    elif request.sort == "recent":
        chosen.sort(key=lambda g: (g["last_seen"], g["id"]), reverse=True)
    else:
        chosen.sort(key=lambda g: (g["first_seen"], g["id"]))
    limit = max(1, min(int(request.limit or 50), 500))
    offset = max(0, int(request.offset or 0))
    return {
        **base,
        "total": len(chosen),
        "counts": counts,
        "open_causes": causes,
        "gaps": chosen[offset : offset + limit],
        "next_offset": offset + limit if offset + limit < len(chosen) else None,
    }


def describe_gap(
    context: ServiceContext, gap_id: str, knowledge_base: str | None = None
) -> dict[str, Any]:
    """One gap: its demand, cause, history and the questions that make it up."""

    require_permission("knowledge.use")
    kb = context.knowledge_base(knowledge_base)
    gap = _load(context, kb, gap_id)
    admin = _admin()
    asks = [
        {
            "question": ask["question"],
            "signal": ask["signal"],
            "modality": ask.get("modality"),
            "asked_at": ask["asked_at"],
            **({"principal": ask.get("principal")} if admin else {}),
        }
        for ask in gap_store.asks(context.state, gap["id"], limit=25)
    ]
    history = [
        {
            "at": event["at"],
            "action": event["action"],
            "actor": event.get("actor"),
            "detail": _event_detail(event, admin),
        }
        for event in gap_store.events(context.state, gap["id"])
    ]
    return {
        **_view(context, gap, _demand(context, kb)),
        "cause_detail": _detail(context, gap),
        "asks": asks,
        "history": history,
        "actions": list(ACTIONS) if allowed("artifacts.manage") else [],
    }


def _event_detail(event: dict[str, Any], admin: bool) -> dict[str, Any]:
    detail = dict(event.get("detail") or {})
    if not admin and event["action"] == "cause" and "not_visible" in detail.values():
        return {key: ("missing" if v == "not_visible" else v) for key, v in detail.items()}
    return detail


@dataclass(frozen=True)
class GapAction:
    gap_id: str
    action: str
    owner: str | None = None
    reason: str | None = None
    target: str | None = None
    text: str | None = None
    candidate_id: str | None = None
    note: str | None = None
    knowledge_base: str | None = None
    actor: str | None = None
    transport: str = "http"


def update_gap(context: ServiceContext, request: GapAction) -> dict[str, Any]:
    """Work a gap. Every change is recorded on its history with who made it."""

    require_permission("artifacts.manage")
    _require_on(context.config)
    kb = context.knowledge_base(request.knowledge_base)
    gap = _load(context, kb, request.gap_id)
    action = str(request.action or "").strip()
    if action not in ACTIONS:
        raise InvalidRequest(f"action must be one of {', '.join(ACTIONS)}")
    actor = effective_principal(request.actor) or request.actor or "operator"
    now = domain.iso(domain.utc_now())
    fields: dict[str, Any] = {"updated_at": now}
    detail: dict[str, Any] = {}
    if action == "assign":
        owner = (request.owner or "").strip() or actor
        fields.update(owner=owner, status="assigned")
        detail = {"owner": owner}
    elif action == "reject":
        reason = (request.reason or "").strip()
        if not reason:
            raise InvalidRequest("say why the gap is rejected: reason is required")
        asks = int((_demand(context, kb).get(gap["id"]) or {}).get("asks") or 0)
        fields.update(status="rejected", rejected_demand=max(1, asks))
        detail = {"reason": reason[:500], "asks": asks}
    elif action == "reopen":
        fields.update(status="open", resolution=None, rejected_demand=None)
    elif action == "fix_applied":
        fields.update(status="fix_applied")
        detail = {"note": (request.note or "")[:500]} if request.note else {}
    else:
        detail = _apply_fix(context, gap, action, request, actor)
        fields.update(status="fix_applied")
    gap_store.update(context.state, kb, gap["id"], **fields)
    domain.record(context.state, kb, gap["id"], action, actor=actor, detail=detail, at=now)
    return {"action": action, "result": detail, "gap": describe_gap(context, gap["id"], kb)}


def _apply_fix(
    context: ServiceContext, gap: dict[str, Any], action: str, request: GapAction, actor: str
) -> dict[str, Any]:
    """Add a source, write a record or accept an alias, through the operation that owns it."""

    if action == "add_source":
        from pheasant.services.quick_add import AddTargetRequest, add_targets

        target = (request.target or "").strip()
        if not target:
            raise InvalidRequest("add_source needs a target: a path, a URL, or gdrive:")
        added = add_targets(
            context, AddTargetRequest(target=target, actor=actor, transport=request.transport)
        )
        names = [str(s.get("name")) for s in added.get("sources") or [] if isinstance(s, dict)]
        return {"target": target, "sources": names}
    if action == "write_record":
        from pheasant.services.artifact_records import WriteRequest, write

        text = (request.text or "").strip()
        if not text:
            raise InvalidRequest("write_record needs the record's text")
        written = write(
            context,
            WriteRequest(
                text=text,
                scope="org",
                kind="fact",
                tags=(RECORD_TAG,),
                channel=request.transport,
            ),
        )
        return {"record_id": written.get("artifact_id")}
    from pheasant.artifacts.formation import admit

    candidate = (request.candidate_id or "").strip() or str(
        (gap.get("cause_detail") or {}).get("candidate_id") or ""
    )
    if not candidate:
        raise InvalidRequest("accept_alias needs candidate_id: no alias was proposed for this gap")
    if context.engine is None:
        raise InvalidRequest("accept_alias is not available on this surface")
    try:
        admitted = admit(context.engine, candidate, admitted_by=actor)
    except (KeyError, ValueError) as exc:
        raise InvalidRequest(str(exc).strip("'\"")) from exc
    return {"candidate_id": candidate, "record_id": admitted.get("record_id")}


def recheck_gap(
    context: ServiceContext, gap_id: str, knowledge_base: str | None = None
) -> dict[str, Any]:
    """Ask one gap's question again now; it closes only if a new document answers."""

    require_permission("artifacts.manage")
    _require_on(context.config)
    kb = context.knowledge_base(knowledge_base)
    gap = _load(context, kb, gap_id)
    if gap["status"] not in domain.WORKING:
        raise InvalidRequest(f"gap {gap['id']} is {gap['status']}; reopen it to ask again")
    outcome = gap_recheck.recheck(
        context.config,
        context.state,
        kb,
        context.searcher,
        gap_ids=[gap["id"]],
        actor=effective_principal(None) or "operator",
    )
    result = (outcome["gaps"] or [{}])[0]
    return {
        "closed": bool(result.get("closed")),
        "document": result.get("document"),
        "gap": describe_gap(context, gap["id"], kb),
    }


@dataclass(frozen=True)
class UnansweredMark:
    question: str | None = None
    interaction_id: str | None = None
    reason: str | None = None
    session_id: str | None = None
    modality: str = "api"
    knowledge_base: str | None = None


def mark_unanswered(context: ServiceContext, request: UnansweredMark) -> dict[str, Any]:
    """A person says an answer did not answer: record it and put it in its gap now."""

    require_permission("knowledge.use")
    _require_on(context.config)
    kb = context.knowledge_base(request.knowledge_base)
    question = (request.question or "").strip()
    reference = (request.interaction_id or "").strip() or None
    if not question and reference:
        rows = context.state.rows(
            "SELECT query_text FROM interaction_events WHERE kb_id=? AND id=?", (kb, reference)
        )
        question = str(rows[0]["query_text"] or "").strip() if rows else ""
    if not question:
        raise InvalidRequest("say which question went unanswered: question is required")
    now = domain.iso(domain.utc_now())
    feedback_id = uuid.uuid4().hex
    principal = effective_principal(None)
    gap_store.add_feedback(
        context.state,
        {
            "id": feedback_id,
            "kb_id": kb,
            "interaction_id": reference,
            "verdict": "not_answered",
            "question": question[:2000],
            "reason": (request.reason or "")[:500] or None,
            "principal": principal,
            "session_id": request.session_id,
            "modality": request.modality,
            "created_at": now,
        },
    )
    ask = domain.Ask(
        id=f"fb:{feedback_id}",
        kb_id=kb,
        signal="not_answered",
        question=question,
        principal=principal,
        session_id=request.session_id,
        modality=request.modality,
        asked_at=now,
    )
    report = domain.ScanReport(enabled=True)
    gaps, redo, placed = domain.group(context.config, context.state, kb, [ask], report)
    gap_id = placed.get(ask.id)
    if gap_id is None:
        return {"recorded": True, "feedback_id": feedback_id, "gap": None}
    pending = [g for g in gaps if g["id"] in redo and g["status"] in domain.WORKING]
    if pending and context.searcher is not None:
        domain.explain(context.config, context.state, kb, pending, context.searcher)
    gap = _load(context, kb, gap_id)
    return {
        "recorded": True,
        "feedback_id": feedback_id,
        "gap": _view(context, gap, _demand(context, kb)),
        "new_gap": report.created > 0,
    }
