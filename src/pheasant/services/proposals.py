from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from pheasant.artifacts.formation import FORMED_TAG
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.identity import effective_principal
from pheasant.services import ServiceContext, artifact_records, audit, kb_scope
from pheasant.services.errors import ProposalDecided, ProposalNotFound

MAX_LISTED = 500


def _here(context: ServiceContext, knowledge_base: str | None) -> bool:
    return context.knowledge_base(knowledge_base) == context.config.knowledge_base_id


def _load(
    context: ServiceContext, proposal_id: str, knowledge_base: str | None = None
) -> dict[str, Any]:
    row = (
        context.state.get_memory_candidate(proposal_id) if _here(context, knowledge_base) else None
    )
    if row is None:
        raise ProposalNotFound(proposal_id)
    return row


def list_proposals(
    context: ServiceContext,
    *,
    status: str | None = "pending",
    rule_id: str | None = None,
    principal: str | None = None,
    limit: int = 100,
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    here = _here(context, knowledge_base)
    formation = getattr(context.config.artifacts.learning, "formation", None)
    return {
        "candidates": context.state.list_memory_candidates(
            status=status or None,
            rule_id=rule_id,
            principal=effective_principal(principal) or None,
            limit=max(1, min(int(limit), MAX_LISTED)),
        )
        if here
        else [],
        "counts": context.state.memory_candidate_counts() if here else {},
        "learning": here and bool(getattr(formation, "enabled", False)),
        "can_review": allowed("artifacts.manage"),
    }


def evidence(
    context: ServiceContext, proposal_id: str, knowledge_base: str | None = None
) -> dict[str, Any]:
    require_permission("knowledge.use")
    row = _load(context, proposal_id, knowledge_base)
    try:
        basis = json.loads(row.get("evidence_json") or "{}")
    except (TypeError, ValueError):
        basis = {}
    event_ids = [str(item) for item in (basis.get("event_ids") or [])]
    interactions = context.state.interaction_events_by_id(event_ids)
    return {
        "candidate": row,
        "evidence": basis,
        "interactions": interactions,
        "named": len(event_ids),
        "found": len(interactions),
    }


def accept(
    context: ServiceContext,
    proposal_id: str,
    *,
    principal: str | None = None,
    channel: str = "api",
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    require_permission("artifacts.manage")
    row = _load(context, proposal_id, knowledge_base)
    who = effective_principal(principal) or channel
    when = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    if row["status"] != "pending" or not context.state.decide_memory_candidate(
        proposal_id, status="admitted", admitted_by=who, when=when
    ):
        raise ProposalDecided(proposal_id, _load(context, proposal_id, knowledge_base)["status"])
    try:
        with kb_scope.bound(context.config.knowledge_base_id):
            written = artifact_records.write(
                context,
                artifact_records.WriteRequest(
                    text=str(row["text"]),
                    scope=str(row["scope"]),
                    subject=row["subject"],
                    kind=str(row["kind"] or "fact"),
                    tags=(str(row["rule_id"]), FORMED_TAG),
                    author=row["written_by"],
                    principal=principal,
                    channel="review",
                ),
            )
    except Exception:
        context.state.reopen_memory_candidate(proposal_id)
        raise
    context.state.set_memory_candidate_record(proposal_id, written["artifact_id"])
    _audit(context, "accepted", row, written["artifact_id"])
    return {
        "candidate_id": proposal_id,
        "record_id": written["artifact_id"],
        "created": written["created"],
        "admitted_by": who,
    }


def reject(
    context: ServiceContext,
    proposal_id: str,
    *,
    principal: str | None = None,
    channel: str = "api",
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    require_permission("artifacts.manage")
    row = _load(context, proposal_id, knowledge_base)
    when = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    decided = context.state.decide_memory_candidate(
        proposal_id,
        status="rejected",
        admitted_by=effective_principal(principal) or channel,
        when=when,
    )
    if decided:
        _audit(context, "rejected", row)
    return {"candidate_id": proposal_id, "rejected": decided}


def _audit(
    context: ServiceContext, what: str, row: dict[str, Any], record_id: str | None = None
) -> None:
    audit.record(
        context.state,
        f"proposal.{what}",
        "proposal",
        str(row["id"]),
        knowledge_base=context.config.knowledge_base_id,
        details={
            "text": str(row["text"])[:300],
            "rule": str(row["rule_id"]),
            **({"record": record_id} if record_id else {}),
        },
    )
