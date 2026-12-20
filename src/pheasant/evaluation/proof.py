from __future__ import annotations

import json
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from pheasant.evaluation.contracts import (
    Polarity,
    Proof,
    Strength,
    TargetType,
    digest,
    utc_now,
)
from pheasant.evaluation.contracts import (
    query_id as make_query_id,
)
from pheasant.evaluation.scope import ledger_clause

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EventKind:
    event_type: str
    polarity: str
    strength: str
    default_weight: float
    note: str


DEFAULT_TAXONOMY: dict[str, EventKind] = {
    kind.event_type: kind
    for kind in (
        EventKind("considered", Polarity.UNKNOWN, Strength.WEAK, 0.0, "seen before truncation"),
        EventKind("served", Polarity.UNKNOWN, Strength.WEAK, 0.0, "exposure, not success"),
        EventKind(
            "included_in_context",
            Polarity.UNKNOWN,
            Strength.MODERATE,
            0.0,
            "an agent read it; that it helped is a separate claim",
        ),
        EventKind("cited", Polarity.POSITIVE, Strength.WEAK, 0.25, "evidence of use, not of truth"),
        EventKind("selected", Polarity.POSITIVE, Strength.MODERATE, 0.5, "observed utility"),
        EventKind(
            "explicit_accept", Polarity.POSITIVE, Strength.STRONG, 1.0, "demonstrated utility"
        ),
        EventKind(
            "downstream_success",
            Polarity.POSITIVE,
            Strength.STRONG,
            1.0,
            "the task the query served completed",
        ),
        EventKind(
            "deterministic_validation_pass",
            Polarity.POSITIVE,
            Strength.CONCLUSIVE,
            1.0,
            "a test or schema check the region does not get to argue with",
        ),
        EventKind(
            "explicit_reject", Polarity.NEGATIVE, Strength.STRONG, -1.0, "demonstrated disutility"
        ),
        EventKind(
            "downstream_failure", Polarity.NEGATIVE, Strength.STRONG, -1.0, "the task failed"
        ),
        EventKind(
            "deterministic_validation_fail",
            Polarity.NEGATIVE,
            Strength.CONCLUSIVE,
            -1.0,
            "verified failure",
        ),
        EventKind(
            "explicit_correction",
            Polarity.NEGATIVE,
            Strength.STRONG,
            -1.0,
            "negative for the corrected claim, at current time",
        ),
        EventKind(
            "superseded",
            Polarity.NEGATIVE,
            Strength.STRONG,
            -1.0,
            "temporal invalidity only; still true under as_of",
        ),
        EventKind(
            "immediate_reformulation",
            Polarity.UNKNOWN,
            Strength.WEAK,
            0.0,
            "friction indicator; the reader may simply have thought of a better question",
        ),
        EventKind(
            "not_selected",
            Polarity.UNKNOWN,
            Strength.WEAK,
            0.0,
            "no default relevance inference -- see the module docstring",
        ),
    )
}

DEFAULT_STRENGTH_MULTIPLIERS: dict[str, float] = {
    Strength.WEAK.value: 0.25,
    Strength.MODERATE.value: 0.5,
    Strength.STRONG.value: 1.0,
    Strength.CONCLUSIVE.value: 1.0,
}

DEFAULT_POSITIVE_FLOOR = 0.2


@dataclass(frozen=True)
class ProofPolicy:
    event_weights: dict[str, float] = field(default_factory=dict)
    strength_multipliers: dict[str, float] = field(default_factory=dict)
    unknown_is_negative: bool = False
    non_selection_is_negative: bool = False
    temporal_decay_enabled: bool = False
    temporal_half_life_days: float = 180.0
    positive_floor: float = DEFAULT_POSITIVE_FLOOR
    minimum_eligible_queries: int = 10
    minimum_evidenced_queries: int = 5
    minimum_independent_interactions: int = 5
    maximum_single_query_proof_share: float = 0.5

    @property
    def policy_digest(self) -> str:
        return digest(
            sorted(self.event_weights.items()),
            sorted(self.strength_multipliers.items()),
            self.unknown_is_negative,
            self.non_selection_is_negative,
            self.temporal_decay_enabled,
            self.temporal_half_life_days,
            self.positive_floor,
        )

    def weight_of(self, event_type: str) -> float:
        kind = DEFAULT_TAXONOMY.get(event_type)
        default = kind.default_weight if kind else 0.0
        return float(self.event_weights.get(event_type, default))

    def strength_of(self, event_type: str) -> str:
        kind = DEFAULT_TAXONOMY.get(event_type)
        return str(kind.strength) if kind else Strength.WEAK.value

    def polarity_of(self, event_type: str) -> str:
        kind = DEFAULT_TAXONOMY.get(event_type)
        if kind is None:
            return Polarity.UNKNOWN.value
        if event_type == "not_selected" and self.non_selection_is_negative:
            return Polarity.NEGATIVE.value
        return str(kind.polarity)

    @classmethod
    def from_config(cls, settings: Any) -> ProofPolicy:
        if settings is None:
            return cls(
                event_weights={k: v.default_weight for k, v in DEFAULT_TAXONOMY.items()},
                strength_multipliers=dict(DEFAULT_STRENGTH_MULTIPLIERS),
            )
        weights = {k: v.default_weight for k, v in DEFAULT_TAXONOMY.items()}
        weights.update(dict(getattr(settings, "event_weights", None) or {}))
        multipliers = dict(DEFAULT_STRENGTH_MULTIPLIERS)
        multipliers.update(dict(getattr(settings, "strength_multipliers", None) or {}))
        return cls(
            event_weights=weights,
            strength_multipliers=multipliers,
            unknown_is_negative=bool(getattr(settings, "unknown_is_negative", False)),
            non_selection_is_negative=bool(getattr(settings, "non_selection_is_negative", False)),
            temporal_decay_enabled=bool(getattr(settings, "temporal_decay_enabled", False)),
            temporal_half_life_days=float(getattr(settings, "temporal_half_life_days", 180.0)),
            positive_floor=float(getattr(settings, "positive_floor", DEFAULT_POSITIVE_FLOOR)),
            minimum_eligible_queries=int(getattr(settings, "minimum_eligible_queries", 10)),
            minimum_evidenced_queries=int(getattr(settings, "minimum_evidenced_queries", 5)),
            minimum_independent_interactions=int(
                getattr(settings, "minimum_independent_interactions", 5)
            ),
            maximum_single_query_proof_share=float(
                getattr(settings, "maximum_single_query_proof_share", 0.5)
            ),
        )


def _days_between(later: str, earlier: str) -> float:
    from datetime import datetime

    def parse(value: str) -> Any:
        text = (value or "").strip().replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            return None

    left, right = parse(later), parse(earlier)
    if left is None or right is None:
        return 0.0
    return max(0.0, (left - right).total_seconds() / 86400.0)


def weigh(
    policy: ProofPolicy,
    event_type: str,
    *,
    strength: str | None = None,
    observed_at: str | None = None,
    now: str | None = None,
    source_reliability: float = 1.0,
) -> tuple[float, dict[str, float]]:
    w_type = policy.weight_of(event_type)
    strength = strength or policy.strength_of(event_type)
    w_strength = float(policy.strength_multipliers.get(strength, 1.0))
    w_temporal = 1.0
    if policy.temporal_decay_enabled and observed_at:
        age = _days_between(now or utc_now(), observed_at)
        half_life = max(1e-6, float(policy.temporal_half_life_days))
        w_temporal = float(0.5 ** (age / half_life))
    w_source = float(source_reliability)
    multipliers = {
        "type": w_type,
        "strength": w_strength,
        "temporal": round(w_temporal, 6),
        "source": w_source,
    }
    return round(w_type * w_strength * w_temporal * w_source, 6), multipliers


def make_proof(
    *,
    kb_id: str,
    query_text: str | None = None,
    query_id: str | None = None,
    target_type: str,
    target_id: str,
    event_type: str,
    policy: ProofPolicy,
    observed_at: str | None = None,
    interaction_id: str | None = None,
    snapshot_id: str | None = None,
    principal_partition: str | None = None,
    position: int | None = None,
    exposed: bool = True,
    outcome_reference: str | None = None,
    reason_code: str = "",
    source_reliability: float = 1.0,
) -> Proof:
    resolved_query = query_id or make_query_id(query_text or "")
    observed = observed_at or utc_now()
    weight, multipliers = weigh(
        policy,
        event_type,
        observed_at=observed,
        source_reliability=source_reliability,
    )
    proof_id = "proof-" + digest(
        kb_id,
        resolved_query,
        target_type,
        target_id,
        event_type,
        interaction_id,
        observed if not interaction_id else None,
        position,
    )
    return Proof(
        proof_id=proof_id,
        kb_id=kb_id,
        query_id=resolved_query,
        target_type=target_type,
        target_id=str(target_id),
        event_type=event_type,
        polarity=policy.polarity_of(event_type),
        strength=policy.strength_of(event_type),
        weight=weight,
        observed_at=observed,
        interaction_id=interaction_id,
        snapshot_id=snapshot_id,
        principal_partition=principal_partition,
        position=position,
        exposed=exposed,
        outcome_reference=outcome_reference,
        reason_code=reason_code,
        multipliers=multipliers,
    )


@dataclass
class TargetEvidence:
    target_id: str
    positive: float = 0.0
    negative: float = 0.0
    proof_ids: list[str] = field(default_factory=list)
    event_types: list[str] = field(default_factory=list)
    best_strength: str = Strength.WEAK.value
    exposures: int = 0

    @property
    def net(self) -> float:
        return round(self.positive - self.negative, 6)

    def conflicted(self, floor: float) -> bool:
        return self.positive >= floor and self.negative >= floor


@dataclass
class QueryEvidence:
    query_id: str
    targets: dict[str, TargetEvidence] = field(default_factory=dict)

    def positives(self, floor: float) -> list[str]:
        return sorted(t.target_id for t in self.targets.values() if t.net >= floor)

    def negatives(self, floor: float) -> list[str]:
        return sorted(t.target_id for t in self.targets.values() if t.net <= -floor)

    def judged(self, floor: float) -> set[str]:
        return set(self.positives(floor)) | set(self.negatives(floor))

    def utility(self, target_id: str) -> float:
        target = self.targets.get(target_id)
        return target.net if target else 0.0

    def proof_ids(self) -> list[str]:
        return sorted({pid for t in self.targets.values() for pid in t.proof_ids})

    def has_judgment(self, floor: float) -> bool:
        return bool(self.positives(floor) or self.negatives(floor))


def aggregate(proofs: list[Proof], policy: ProofPolicy) -> dict[str, QueryEvidence]:
    out: dict[str, QueryEvidence] = defaultdict(lambda: QueryEvidence(query_id=""))
    for proof in proofs:
        evidence = out[proof.query_id]
        if not evidence.query_id:
            evidence.query_id = proof.query_id
        target = evidence.targets.setdefault(
            proof.target_id, TargetEvidence(target_id=proof.target_id)
        )
        target.proof_ids.append(proof.proof_id)
        target.event_types.append(proof.event_type)
        if proof.exposed:
            target.exposures += 1
        try:
            if Strength(proof.strength).rank > Strength(target.best_strength).rank:
                target.best_strength = proof.strength
        except ValueError:
            pass
        if proof.polarity == Polarity.POSITIVE.value:
            target.positive = round(target.positive + abs(proof.weight), 6)
        elif proof.polarity == Polarity.NEGATIVE.value:
            target.negative = round(target.negative + abs(proof.weight), 6)
        elif policy.unknown_is_negative:
            target.negative = round(target.negative + abs(proof.weight), 6)
    return dict(out)


def conflict_rate(evidence: dict[str, QueryEvidence], policy: ProofPolicy) -> tuple[int, int]:
    total = 0
    conflicted = 0
    for query in evidence.values():
        for target in query.targets.values():
            if target.positive or target.negative:
                total += 1
                if target.conflicted(policy.positive_floor):
                    conflicted += 1
    return conflicted, total


@dataclass
class Sufficiency:
    sufficient: bool
    eligible_queries: int
    evidenced_queries: int
    independent_interactions: int
    max_single_query_share: float
    reasons: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "sufficient": self.sufficient,
            "eligible_queries": self.eligible_queries,
            "evidenced_queries": self.evidenced_queries,
            "independent_interactions": self.independent_interactions,
            "max_single_query_share": self.max_single_query_share,
            "reasons": list(self.reasons),
        }


def assess_sufficiency(
    policy: ProofPolicy,
    *,
    eligible_query_ids: list[str],
    evidence: dict[str, QueryEvidence],
    proofs: list[Proof],
) -> Sufficiency:
    eligible = len(eligible_query_ids)
    evidenced = sum(
        1
        for qid in eligible_query_ids
        if qid in evidence and evidence[qid].has_judgment(policy.positive_floor)
    )
    interactions = len({p.interaction_id for p in proofs if p.interaction_id})
    per_query: dict[str, int] = defaultdict(int)
    for proof in proofs:
        if proof.polarity != Polarity.UNKNOWN.value:
            per_query[proof.query_id] += 1
    judged_total = sum(per_query.values())
    share = (max(per_query.values()) / judged_total) if judged_total else 0.0

    reasons: list[str] = []
    if eligible < policy.minimum_eligible_queries:
        reasons.append(f"eligible queries {eligible} < {policy.minimum_eligible_queries}")
    if evidenced < policy.minimum_evidenced_queries:
        reasons.append(f"evidenced queries {evidenced} < {policy.minimum_evidenced_queries}")
    if interactions < policy.minimum_independent_interactions:
        reasons.append(
            f"independent interactions {interactions} < {policy.minimum_independent_interactions}"
        )
    if judged_total and share > policy.maximum_single_query_proof_share:
        reasons.append(
            f"one query supplies {share:.0%} of judged proof "
            f"(> {policy.maximum_single_query_proof_share:.0%})"
        )
    return Sufficiency(
        sufficient=not reasons,
        eligible_queries=eligible,
        evidenced_queries=evidenced,
        independent_interactions=interactions,
        max_single_query_share=round(share, 4),
        reasons=reasons,
    )


def project_from_interactions(
    state: Any,
    kb_id: str,
    policy: ProofPolicy,
    *,
    since: str | None = None,
    limit: int = 20_000,
) -> list[Proof]:
    clauses, params = ledger_clause(kb_id)
    clauses = [*clauses, "query_text IS NOT NULL", "query_text <> ''"]
    if since:
        clauses.append("started_at >= ?")
        params.append(since)
    try:
        rows = state.rows(
            "SELECT id, query_text, started_at, session_id, principal, result_ids_json "
            f"FROM interaction_events WHERE {' AND '.join(clauses)} "
            "ORDER BY started_at, id LIMIT ?",
            (*params, int(limit)),
        )
    except Exception:  # noqa: BLE001 - a region with observation off has no rows
        logger.debug("evaluation: interaction ledger unavailable", exc_info=True)
        return []

    out: list[Proof] = []
    for row in rows:
        try:
            result_ids = [str(item) for item in json.loads(row["result_ids_json"] or "[]")]
        except (TypeError, ValueError):
            result_ids = []
        partition = partition_token(kb_id, row["principal"], row["session_id"])
        for position, target_id in enumerate(result_ids, start=1):
            out.append(
                make_proof(
                    kb_id=kb_id,
                    query_text=str(row["query_text"]),
                    target_type=TargetType.ARTIFACT.value,
                    target_id=target_id,
                    event_type="served",
                    policy=policy,
                    observed_at=str(row["started_at"]),
                    interaction_id=str(row["id"]),
                    principal_partition=partition,
                    position=position,
                    reason_code="ledger_exposure",
                )
            )
    return out


def project_from_admitted_candidates(
    state: Any, kb_id: str, policy: ProofPolicy, *, limit: int = 1000
) -> list[Proof]:
    try:
        candidates = state.list_memory_candidates(status="admitted", limit=int(limit))
    except Exception:  # noqa: BLE001 - formation is optional
        logger.debug("evaluation: memory candidates unavailable", exc_info=True)
        return []

    out: list[Proof] = []
    for candidate in candidates:
        record_id = candidate.get("record_id")
        if not record_id:
            continue
        try:
            evidence = json.loads(candidate.get("evidence_json") or "{}")
        except (TypeError, ValueError):
            continue
        query_text = evidence.get("query")
        if not query_text:
            continue
        out.append(
            make_proof(
                kb_id=kb_id,
                query_text=str(query_text),
                target_type=TargetType.MEMORY.value,
                target_id=str(record_id),
                event_type="explicit_accept",
                policy=policy,
                observed_at=str(candidate.get("decided_at") or candidate.get("last_seen") or ""),
                principal_partition=partition_token(kb_id, candidate.get("written_by"), None),
                reason_code="candidate_admitted",
            )
        )
    return out


def partition_token(kb_id: str, principal: Any, session: Any) -> str | None:
    if not principal and not session:
        return None
    return "part-" + digest(kb_id, principal or "", session or "")
