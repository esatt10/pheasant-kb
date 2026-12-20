from __future__ import annotations

from typing import Any

from pheasant.evaluation.contracts import (
    EVALUATION_SCHEMA_VERSION,
    Classification,
    MetricStatus,
    Polarity,
    Strength,
    query_id,
)
from pheasant.evaluation.proof import (
    DEFAULT_TAXONOMY,
    ProofPolicy,
    make_proof,
    partition_token,
)
from pheasant.evaluation.runner import (
    RunOutcome,
    reclaim_interrupted_runs,
    run_evaluation,
)
from pheasant.evaluation.store import (
    active_run,
    latest_run,
    list_runs,
    load_report,
    metric_trend,
    run_status,
)

__all__ = [
    "DEFAULT_TAXONOMY",
    "EVALUATION_SCHEMA_VERSION",
    "Classification",
    "MetricStatus",
    "Polarity",
    "ProofPolicy",
    "RunOutcome",
    "Strength",
    "latest_report",
    "latest_run",
    "list_runs",
    "progress",
    "query_id",
    "reclaim_interrupted_runs",
    "record_evidence",
    "run",
    "run_status",
    "trend",
]


def record_evidence(
    state: Any,
    config: Any,
    *,
    query: str,
    target_id: str,
    event_type: str,
    target_type: str = "artifact",
    interaction_id: str | None = None,
    principal: str | None = None,
    session_id: str | None = None,
    position: int | None = None,
    outcome_reference: str | None = None,
    reason_code: str = "",
    observed_at: str | None = None,
) -> dict[str, Any]:
    if event_type not in DEFAULT_TAXONOMY:
        raise ValueError(
            f"Unknown evidence event type: {event_type}. "
            f"Known types: {', '.join(sorted(DEFAULT_TAXONOMY))}"
        )
    from pheasant.evaluation import store as evaluation_store

    policy = ProofPolicy.from_config(getattr(config.evaluation, "proof", None))
    proof = make_proof(
        kb_id=config.knowledge_base_id,
        query_text=query,
        target_type=target_type,
        target_id=target_id,
        event_type=event_type,
        policy=policy,
        observed_at=observed_at,
        interaction_id=interaction_id,
        principal_partition=partition_token(config.knowledge_base_id, principal, session_id),
        position=position,
        outcome_reference=outcome_reference,
        reason_code=reason_code,
    )
    written = evaluation_store.save_proofs(state, [proof])
    return {
        "proof_id": proof.proof_id,
        "query_id": proof.query_id,
        "polarity": proof.polarity,
        "strength": proof.strength,
        "weight": proof.weight,
        "multipliers": proof.multipliers,
        "recorded": bool(written),
    }


def run(engine: Any, **kwargs: Any) -> RunOutcome:
    return run_evaluation(engine, **kwargs)


def latest_report(state: Any, kb_id: str) -> dict[str, Any] | None:
    latest = latest_run(state, kb_id)
    if latest is None:
        return None
    return load_report(state, str(latest["run_id"]))


def trend(state: Any, kb_id: str, metric_id: str, **kwargs: Any) -> list[dict[str, Any]]:
    return metric_trend(state, kb_id, metric_id, **kwargs)


def progress(state: Any, kb_id: str, run_id: str | None = None) -> dict[str, Any]:
    if run_id:
        found = run_status(state, run_id)
        return found or {"run_id": run_id, "status": "unknown"}
    live = active_run(state, kb_id)
    if live is not None:
        return live
    latest = latest_run(state, kb_id)
    if latest is None:
        return {"status": "none", "detail": "no evaluation batch has run for this knowledge base"}
    return run_status(state, str(latest["run_id"])) or {"status": "none"}
