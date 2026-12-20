from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from pheasant.tuning.contracts import ParameterPoint, Proposal
from pheasant.tuning.space import REFUSION, REQUERY, Parameter, ParameterSpace

logger = logging.getLogger(__name__)

MIN_ACTIONABLE_SHARE = 0.34

HALVING_ROUNDS = 3
FIRST_ROUND_SHARE = 0.34


@dataclass(frozen=True)
class Budget:
    refusion_trials: int = 400
    requery_trials: int = 24
    max_searches: int = 5000

    def as_dict(self) -> dict[str, int]:
        return {
            "refusion_trials": self.refusion_trials,
            "requery_trials": self.requery_trials,
            "max_searches": self.max_searches,
        }


def stages_to_explore(histogram: dict[str, Any], *, limit: int = 3) -> list[str]:
    from pheasant.tuning.stages import ACTIONABLE_STAGES

    ranked = [
        entry["stage"]
        for entry in histogram.get("ranked") or []
        if entry["stage"] in ACTIONABLE_STAGES
    ]
    return ranked[:limit]


def propose(
    space: ParameterSpace,
    baseline: dict[str, float],
    histogram: dict[str, Any],
    *,
    budget: Budget | None = None,
    generation: int = 0,
    current: dict[str, float] | None = None,
) -> list[Proposal]:
    budget = budget or Budget()
    current = dict(current or baseline)
    baseline_point = ParameterPoint.of(baseline)

    share = histogram.get("actionable_share")
    if share is not None and float(share) < MIN_ACTIONABLE_SHARE:
        logger.info(
            "tuning: %.0f%% of misses are outside any tunable stage; proposing nothing",
            float(share) * 100,
        )
        return []

    stages = stages_to_explore(histogram)
    if not stages:
        return []

    seen: set[str] = {ParameterPoint.of(current).point_id, baseline_point.point_id}
    proposals: list[Proposal] = []
    counts = {REFUSION: 0, REQUERY: 0}
    limits = {REFUSION: budget.refusion_trials, REQUERY: budget.requery_trials}

    for cost_class in (REFUSION, REQUERY):
        for stage in stages:
            for parameter in space.for_stage(stage):
                if parameter.cost_class != cost_class:
                    continue
                for value in parameter.neighbours(current.get(parameter.name, 0.0)):
                    if counts[cost_class] >= limits[cost_class]:
                        break
                    values = dict(current)
                    values[parameter.name] = value
                    point = ParameterPoint.of(values, parent=baseline_point)
                    if point.point_id in seen:
                        continue
                    seen.add(point.point_id)
                    counts[cost_class] += 1
                    proposals.append(
                        Proposal(
                            point=point,
                            motivating_stage=stage,
                            rationale=_rationale(parameter, stage, histogram, value, current),
                            cost_class=cost_class,
                            strategy="coordinate_descent",
                            generation=generation,
                        )
                    )
    return proposals


def _rationale(
    parameter: Parameter,
    stage: str,
    histogram: dict[str, Any],
    value: float,
    current: dict[str, float],
) -> str:
    misses = int(histogram.get("counts", {}).get(stage, 0))
    total = int(histogram.get("misses", 0)) or 1
    was = current.get(parameter.name)
    return (
        f"{misses} of {total} misses ({misses / total:.0%}) were attributed to {stage}; "
        f"{parameter.name} acts on that stage. Trying {value:g} in place of "
        f"{was:g}. {parameter.rationale}"
        if was is not None
        else f"{misses} of {total} misses were attributed to {stage}; trying "
        f"{parameter.name}={value:g}. {parameter.rationale}"
    )


def halving_schedule(
    query_ids: list[str],
    trial_count: int,
    *,
    rounds: int = HALVING_ROUNDS,
    first_share: float = FIRST_ROUND_SHARE,
) -> list[tuple[int, int]]:
    total = len(query_ids)
    if trial_count <= 2 or total < 6 or rounds <= 1:
        return [(total, trial_count)]
    schedule: list[tuple[int, int]] = []
    queries = max(1, int(total * first_share))
    carried = trial_count
    for index in range(rounds):
        last = index == rounds - 1
        schedule.append((total if last else min(total, queries), max(1, carried)))
        queries = min(total, queries * 2)
        carried = max(1, carried // 2)
    return schedule


def select_survivors(
    scored: list[tuple[str, float]],
    keep: int,
) -> list[str]:
    ordered = sorted(scored, key=lambda pair: (-pair[1], pair[0]))
    return [point_id for point_id, _ in ordered[: max(1, keep)]]
