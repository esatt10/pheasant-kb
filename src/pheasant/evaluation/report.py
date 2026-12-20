from __future__ import annotations

from typing import Any

from pheasant.evaluation.contracts import (
    Classification,
    GateResult,
    MetricResult,
    MetricStatus,
)

HEALTH_VECTOR: tuple[tuple[str, str], ...] = (
    ("query_evidence_coverage", "evidence_coverage"),
    ("known_positive_recall_at_5", "known_positive_retrieval_at_5"),
    ("known_positive_reciprocal_rank", "known_positive_reciprocal_rank"),
    ("negative_exposure_at_5", "known_negative_exposure_at_5"),
    ("memory_attributable_gain", "memory_attributable_gain"),
    ("future_query_generalization", "future_query_generalization"),
    ("control_regression_rate", "control_regression"),
    ("generalization_gap", "generalization_gap"),
)


def _find(
    results: list[MetricResult],
    metric_id: str,
    variant_id: str | None = None,
    cohort_id: str | None = None,
) -> Any:
    for result in results:
        if result.metric_id != metric_id:
            continue
        if variant_id is not None and result.scope.variant_id != variant_id:
            continue
        if cohort_id is not None and result.scope.cohort_id != cohort_id:
            continue
        return result
    return None


def health_vector(
    results: list[MetricResult], *, primary_variant: str, cohort_id: str | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for metric_id, label in HEALTH_VECTOR:
        result = (
            _find(results, metric_id, primary_variant, cohort_id)
            or _find(results, metric_id, primary_variant)
            or _find(results, metric_id)
        )
        if result is None:
            out[label] = {
                "metric_id": metric_id,
                "value": None,
                "status": MetricStatus.NOT_APPLICABLE.value,
            }
            continue
        out[label] = {
            "metric_id": result.metric_id,
            "value": result.value,
            "status": result.status,
            "numerator": result.numerator,
            "denominator": result.denominator,
            "classification": result.classification,
        }
    return out


def end_user_explanation(
    results: list[MetricResult],
    gates: list[GateResult],
    *,
    baseline_variant: str,
    treatment_variant: str,
    cohort_id: str | None = None,
) -> str:
    coverage = _find(results, "query_evidence_coverage", None, cohort_id) or _find(
        results, "query_evidence_coverage"
    )
    recall = _find(results, "known_positive_recall_at_5", treatment_variant, cohort_id) or _find(
        results, "known_positive_recall_at_5", treatment_variant
    )
    base_recall = _find(
        results, "known_positive_recall_at_5", baseline_variant, cohort_id
    ) or _find(results, "known_positive_recall_at_5", baseline_variant)
    gain = _find(results, "memory_attributable_gain", treatment_variant, cohort_id) or _find(
        results, "memory_attributable_gain", treatment_variant
    )
    control = _find(results, "control_regression_rate", treatment_variant)
    failed = [gate for gate in gates if not gate.passed]

    parts: list[str] = []
    if recall is not None and recall.value is not None and base_recall is not None:
        if base_recall.value is not None:
            parts.append(
                f"Known-useful content reached the top five for {recall.value:.1%} of evidenced "
                f"queries under {treatment_variant}, against {base_recall.value:.1%} under "
                f"{baseline_variant} "
                f"({int(recall.numerator or 0)} and {int(base_recall.numerator or 0)} of "
                f"{int(recall.denominator or 0)} queries respectively)."
            )
        else:
            parts.append(
                f"Known-useful content reached the top five for {recall.value:.1%} of "
                f"{int(recall.denominator or 0)} evidenced queries."
            )
    if gain is not None and gain.value is not None:
        operands = gain.operands or {}
        parts.append(
            f"The memory system moved the first known-good result by {gain.value:+.3f} reciprocal "
            f"rank on average across {int(gain.denominator or 0)} paired queries "
            f"({operands.get('improved_queries', 0)} improved, "
            f"{operands.get('regressed_queries', 0)} regressed)."
        )
    if control is not None and control.value is not None:
        parts.append(
            "No control query regressed."
            if control.value == 0
            else f"{control.value:.1%} of control queries regressed, which is unintended."
        )
    if coverage is not None and coverage.value is not None:
        parts.append(
            f"Only {int(coverage.numerator or 0)} of {int(coverage.denominator or 0)} eligible "
            f"queries had positive or negative outcome evidence, so this demonstrates a change "
            f"for the evidenced subset rather than exhaustive corpus accuracy."
        )
    else:
        parts.append(
            "No query in this cohort carried outcome evidence, so nothing here demonstrates "
            "retrieval utility -- only structural and operational behaviour was measured."
        )
    if failed:
        parts.append(
            "Hard gates failed: "
            + "; ".join(f"{gate.gate_id} ({gate.detail})" for gate in failed)
            + ". No promotion is possible while these fail."
        )
    return " ".join(parts)


def agent_explanation(
    results: list[MetricResult],
    gates: list[GateResult],
    *,
    snapshot_id: str,
    baseline_variant: str,
    treatment_variant: str,
    sufficiency: dict[str, Any],
    allowed_actions: list[str],
) -> dict[str, Any]:
    deltas = {
        result.metric_id: {
            "value": result.value,
            "denominator": result.denominator,
            "status": result.status,
            "baseline_variant": (result.operands or {}).get("baseline_variant"),
        }
        for result in results
        if result.metric_id
        in {
            "memory_attributable_gain",
            "learned_query_gain",
            "future_query_generalization",
            "generalization_gap",
            "control_regression_rate",
        }
        and result.scope.variant_id == treatment_variant
    }
    attribution = [
        {
            "variant_id": result.scope.variant_id,
            "metric_id": result.metric_id,
            "value": result.value,
            "denominator": result.denominator,
        }
        for result in results
        if result.metric_id == "steering_lift"
    ]
    return {
        "snapshot_id": snapshot_id,
        "baseline_variant": baseline_variant,
        "treatment_variant": treatment_variant,
        "status": "pass" if all(gate.passed for gate in gates) else "fail",
        "evidence_sufficiency": sufficiency,
        "metric_deltas": deltas,
        "attribution": attribution,
        "gates": [gate.as_dict() for gate in gates],
        "limitations": [
            result.does_not_support
            for result in results
            if result.does_not_support and result.scope.variant_id == treatment_variant
        ][:10],
        "allowed_next_actions": allowed_actions,
    }


def developer_explanation(
    results: list[MetricResult],
    per_query: list[MetricResult],
    *,
    snapshot_diff: list[str],
    cohorts: dict[str, Any],
    replay_failures: dict[str, dict[str, str]],
    runtime: dict[str, Any],
    versions: dict[str, Any],
) -> dict[str, Any]:
    worst: list[dict[str, Any]] = []
    for result in results:
        for item in (result.operands or {}).get("worst_regressions", []) or []:
            worst.append({"metric_id": result.metric_id, **item})
    worst.sort(key=lambda item: item.get("delta", 0.0))
    return {
        "snapshot_diff": snapshot_diff,
        "cohorts": cohorts,
        "metrics": [result.as_dict() for result in results],
        "per_query": [result.as_dict() for result in per_query],
        "worst_regressions": worst[:20],
        "excluded_queries": replay_failures,
        "runtime": runtime,
        "versions": versions,
    }


def composite(results: list[MetricResult], weights: dict[str, float]) -> dict[str, Any]:
    if not weights:
        return {"enabled": False, "reason": "no weights configured"}
    included: dict[str, float] = {}
    excluded: dict[str, str] = {}
    for metric_id, weight in weights.items():
        result = _find(results, metric_id)
        if result is None or result.value is None:
            excluded[metric_id] = "not computed"
            continue
        if result.status in {
            MetricStatus.INSUFFICIENT_EVIDENCE.value,
            MetricStatus.NOT_APPLICABLE.value,
        }:
            excluded[metric_id] = result.status
            continue
        if result.value <= 0:
            excluded[metric_id] = "non-positive value: a geometric mean is undefined"
            continue
        included[metric_id] = weight
    if not included:
        return {"enabled": True, "value": None, "included": {}, "excluded": excluded}
    total = sum(included.values())
    value = 1.0
    for metric_id, weight in included.items():
        result = _find(results, metric_id)
        value *= float(result.value) ** (weight / total)
    return {
        "enabled": True,
        "value": round(value, 6),
        "included": {k: round(v / total, 6) for k, v in included.items()},
        "excluded": excluded,
        "label": "weighted geometric mean of the included components",
        "not": "factual accuracy",
    }


def classification_breakdown(results: list[MetricResult]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {kind.value: [] for kind in Classification}
    for result in results:
        out.setdefault(result.classification, []).append(result.metric_id)
    return {kind: sorted(set(ids)) for kind, ids in out.items() if ids}
