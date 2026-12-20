from __future__ import annotations

from typing import Any

from pheasant import decision
from pheasant.search.ranking import BOUNDS, PARAMETER_STAGES
from pheasant.tuning.contracts import Comparison

HOLDOUT_MIN_DELTA = 0.005

CONTROL_MAX_REGRESSION = 0.01

MIN_PAIRED_QUERIES = 20

MAX_STAGE_GROWTH_SHARE = 0.15


def gate(
    gate_id: str,
    passed: bool,
    *,
    summary: str,
    observed: Any = None,
    threshold: Any = None,
    blocking: bool = True,
) -> dict[str, Any]:
    return decision.Gate(
        gate_id=gate_id,
        passed=bool(passed),
        summary=summary,
        observed=observed,
        threshold=threshold,
        blocking=blocking,
    ).as_dict()


def evaluate(
    *,
    search_comparison: Comparison | None,
    holdout_comparison: Comparison | None,
    control_comparison: Comparison | None,
    baseline_histogram: dict[str, Any],
    winning_histogram: dict[str, Any],
    parameters: dict[str, float],
    min_paired: int = MIN_PAIRED_QUERIES,
) -> list[dict[str, Any]]:
    gates: list[dict[str, Any]] = []

    paired = search_comparison.paired_queries if search_comparison else 0
    gates.append(
        gate(
            "sufficient_evidence",
            paired >= min_paired,
            summary=(
                f"{paired} paired queries on the search cohort; "
                f"{min_paired} required before a delta may decide anything"
            ),
            observed=paired,
            threshold=min_paired,
        )
    )

    if holdout_comparison is None:
        gates.append(
            gate(
                "holdout_confirms",
                False,
                summary=(
                    "no holdout cohort was available, so the improvement could not be "
                    "separated from selection on the queries the search chose it with"
                ),
                observed=None,
                threshold=HOLDOUT_MIN_DELTA,
            )
        )
    else:
        gates.append(
            gate(
                "holdout_confirms",
                holdout_comparison.delta >= HOLDOUT_MIN_DELTA
                and holdout_comparison.paired_queries >= min_paired,
                summary=(
                    f"holdout delta {holdout_comparison.delta:+.4f} over "
                    f"{holdout_comparison.paired_queries} paired queries "
                    f"({holdout_comparison.substituted})"
                ),
                observed=holdout_comparison.delta,
                threshold=HOLDOUT_MIN_DELTA,
            )
        )

    if control_comparison is None:
        gates.append(
            gate(
                "control_does_not_regress",
                False,
                summary="no control cohort was available; regression elsewhere was not checked",
                blocking=False,
            )
        )
    else:
        gates.append(
            gate(
                "control_does_not_regress",
                control_comparison.delta >= -CONTROL_MAX_REGRESSION,
                summary=(
                    f"control delta {control_comparison.delta:+.4f} over "
                    f"{control_comparison.paired_queries} paired queries; "
                    f"a fall beyond {CONTROL_MAX_REGRESSION} blocks promotion"
                ),
                observed=control_comparison.delta,
                threshold=-CONTROL_MAX_REGRESSION,
            )
        )

    evaluated = max(1, int(winning_histogram.get("evaluated") or 0))
    before = baseline_histogram.get("counts") or {}
    after = winning_histogram.get("counts") or {}
    grown = {
        stage: (int(after.get(stage, 0)) - int(before.get(stage, 0)))
        for stage in set(before) | set(after)
        if stage != "served"
    }
    worst_stage, worst_growth = max(grown.items(), key=lambda pair: pair[1], default=("", 0))
    share = worst_growth / evaluated
    gates.append(
        gate(
            "no_stage_collapse",
            share <= MAX_STAGE_GROWTH_SHARE,
            summary=(
                f"the largest stage regression is {worst_stage or 'none'} "
                f"(+{worst_growth} misses, {share:.1%} of {evaluated} queries); "
                f"above {MAX_STAGE_GROWTH_SHARE:.0%} the change is trading one "
                "failure mode for another rather than fixing anything"
            ),
            observed=share,
            threshold=MAX_STAGE_GROWTH_SHARE,
        )
    )

    outside = {
        name: value
        for name, value in parameters.items()
        if name in BOUNDS and not BOUNDS[name][0] <= float(value) <= BOUNDS[name][1]
    }
    unknown = sorted(set(parameters) - set(PARAMETER_STAGES))
    gates.append(
        gate(
            "parameters_within_bounds",
            not outside and not unknown,
            summary=(
                "every parameter is a known ranking parameter inside its bounds"
                if not outside and not unknown
                else f"out of bounds: {outside or {}}; unknown: {unknown}"
            ),
            observed={"out_of_bounds": outside, "unknown": unknown},
        )
    )
    return gates


def blocking_failures(gates: list[dict[str, Any]]) -> list[str]:
    return decision.blocking_failures(gates)
