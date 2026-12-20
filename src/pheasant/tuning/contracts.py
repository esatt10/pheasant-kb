from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from pheasant import decision
from pheasant.evaluation.contracts import digest, utc_now

__all__ = [
    "Comparison",
    "Decision",
    "Diagnosis",
    "Experiment",
    "ParameterPoint",
    "Proposal",
    "StageAttribution",
    "Trial",
    "TuningBundle",
    "digest",
    "utc_now",
]


@dataclass(frozen=True)
class StageAttribution:
    query_id: str
    target_id: str
    stage: str
    reason: str
    actionable: bool = False
    detail: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Diagnosis:
    diagnosis_id: str
    kb_id: str
    snapshot_id: str
    cohort_id: str
    cohort_name: str
    baseline_point_id: str
    histogram: dict[str, Any]
    attributions: tuple[StageAttribution, ...] = ()
    unevidenced_queries: int = 0
    created_at: str = field(default_factory=utc_now)
    summary: str = ""

    @property
    def dominant_stage(self) -> str:
        return str(self.histogram.get("dominant_stage") or "")

    @property
    def actionable_share(self) -> float | None:
        share = self.histogram.get("actionable_share")
        return None if share is None else float(share)

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["attributions"] = [item.as_dict() for item in self.attributions]
        return payload


@dataclass(frozen=True)
class ParameterPoint:
    point_id: str
    values: dict[str, float]
    parent_point_id: str = ""
    delta: dict[str, tuple[float, float]] = field(default_factory=dict)

    @classmethod
    def of(
        cls,
        values: dict[str, float],
        *,
        parent: ParameterPoint | None = None,
    ) -> ParameterPoint:
        ordered = {name: float(values[name]) for name in sorted(values)}
        point_id = "pt-" + digest(sorted(ordered.items()))
        delta: dict[str, tuple[float, float]] = {}
        if parent is not None:
            delta = {
                name: (parent.values.get(name, value), value)
                for name, value in ordered.items()
                if parent.values.get(name) != value
            }
        return cls(
            point_id=point_id,
            values=ordered,
            parent_point_id=parent.point_id if parent else "",
            delta=delta,
        )

    def describe_delta(self) -> str:
        if not self.delta:
            return "baseline"
        return ", ".join(
            f"{name}: {before:g} -> {after:g}"
            for name, (before, after) in sorted(self.delta.items())
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "point_id": self.point_id,
            "values": dict(self.values),
            "parent_point_id": self.parent_point_id,
            "delta": {name: list(pair) for name, pair in self.delta.items()},
            "delta_description": self.describe_delta(),
        }


@dataclass(frozen=True)
class Proposal:
    point: ParameterPoint
    motivating_stage: str
    rationale: str
    cost_class: str = "refusion"
    strategy: str = ""
    generation: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "point": self.point.as_dict(),
            "motivating_stage": self.motivating_stage,
            "rationale": self.rationale,
            "cost_class": self.cost_class,
            "strategy": self.strategy,
            "generation": self.generation,
        }


@dataclass
class Trial:
    trial_id: str
    experiment_id: str
    proposal: Proposal
    cohort_id: str
    cohort_name: str
    metrics: dict[str, float] = field(default_factory=dict)
    histogram: dict[str, Any] = field(default_factory=dict)
    evaluated_queries: int = 0
    excluded_queries: int = 0
    exclusion_reasons: dict[str, int] = field(default_factory=dict)
    duration_ms: float = 0.0
    searches: int = 0
    created_at: str = field(default_factory=utc_now)
    failed: str = ""

    @classmethod
    def identity(cls, experiment_id: str, point_id: str, cohort_id: str) -> str:
        return "trial-" + digest(experiment_id, point_id, cohort_id)

    def validate(self) -> list[str]:
        problems: list[str] = []
        if self.failed:
            return problems
        if not self.metrics:
            problems.append("no metrics")
        if not self.evaluated_queries:
            problems.append("no denominator: zero queries evaluated")
        if not self.proposal.motivating_stage:
            problems.append("proposal names no motivating stage")
        if self.proposal.point.parent_point_id and not self.proposal.point.delta:
            problems.append("a non-baseline point declares no parameter delta")
        return problems

    def as_dict(self) -> dict[str, Any]:
        return {
            "trial_id": self.trial_id,
            "experiment_id": self.experiment_id,
            "proposal": self.proposal.as_dict(),
            "cohort_id": self.cohort_id,
            "cohort_name": self.cohort_name,
            "metrics": dict(self.metrics),
            "histogram": dict(self.histogram),
            "evaluated_queries": self.evaluated_queries,
            "excluded_queries": self.excluded_queries,
            "exclusion_reasons": dict(self.exclusion_reasons),
            "duration_ms": round(self.duration_ms, 3),
            "searches": self.searches,
            "created_at": self.created_at,
            "failed": self.failed,
        }


@dataclass(frozen=True)
class Comparison:
    metric: str
    baseline_trial_id: str
    treatment_trial_id: str
    baseline_value: float
    treatment_value: float
    delta: float
    paired_queries: int
    improved_queries: int = 0
    regressed_queries: int = 0
    unchanged_queries: int = 0
    excluded_queries: int = 0
    exclusion_reasons: dict[str, int] = field(default_factory=dict)

    @property
    def formula(self) -> str:
        return f"delta({self.metric}) = treatment - baseline"

    @property
    def substituted(self) -> str:
        return (
            f"delta({self.metric}) = {self.treatment_value:.6f} - {self.baseline_value:.6f}"
            f" = {self.delta:+.6f} over {self.paired_queries} paired queries"
        )

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["formula"] = self.formula
        payload["substituted"] = self.substituted
        return payload


@dataclass(frozen=True)
class Decision:
    decision_id: str
    experiment_id: str
    outcome: str
    reason: str
    winning_point_id: str = ""
    comparisons: tuple[Comparison, ...] = ()
    gates: tuple[dict[str, Any], ...] = ()
    holdout_confirmed: bool = False
    control_regressed: bool = False
    created_at: str = field(default_factory=utc_now)

    @property
    def gates_passed(self) -> bool:
        return decision.all_passed(self.gates)

    def as_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "experiment_id": self.experiment_id,
            "outcome": self.outcome,
            "reason": self.reason,
            "winning_point_id": self.winning_point_id,
            "comparisons": [item.as_dict() for item in self.comparisons],
            "gates": [dict(gate) for gate in self.gates],
            "gates_passed": self.gates_passed,
            "holdout_confirmed": self.holdout_confirmed,
            "control_regressed": self.control_regressed,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class Experiment:
    experiment_id: str
    kb_id: str
    snapshot_id: str
    cohort_id: str
    holdout_cohort_id: str
    control_cohort_id: str
    space_digest: str
    budget: dict[str, int]
    baseline_point: ParameterPoint
    mode: str = "batch"
    created_at: str = field(default_factory=utc_now)

    @classmethod
    def identity(
        cls,
        kb_id: str,
        snapshot_id: str,
        space_digest: str,
        cohort_id: str,
        budget: dict[str, int],
        baseline_point_id: str,
    ) -> str:
        return "exp-" + digest(
            kb_id,
            snapshot_id,
            space_digest,
            cohort_id,
            sorted(budget.items()),
            baseline_point_id,
        )

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["baseline_point"] = self.baseline_point.as_dict()
        return payload


@dataclass(frozen=True)
class TuningBundle:
    bundle_id: str
    kb_id: str
    experiment_id: str
    decision_id: str
    snapshot_id: str
    parameters: dict[str, float]
    replaces: dict[str, float] = field(default_factory=dict)
    metrics: dict[str, float] = field(default_factory=dict)
    comparisons: tuple[dict[str, Any], ...] = ()
    gates: tuple[dict[str, Any], ...] = ()
    diagnosis_id: str = ""
    motivating_stage: str = ""
    rationale: str = ""
    created_at: str = field(default_factory=utc_now)
    applied_at: str = ""
    applied_by: str = ""

    @classmethod
    def identity(cls, parameters: dict[str, float]) -> str:
        return "bundle-" + digest(sorted((k, float(v)) for k, v in parameters.items()))

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["comparisons"] = [dict(item) for item in self.comparisons]
        payload["gates"] = [dict(item) for item in self.gates]
        return payload
