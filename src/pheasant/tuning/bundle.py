from __future__ import annotations

import logging
from typing import Any

from pheasant.search.ranking import PARAMETER_STAGES, clamp
from pheasant.tuning.contracts import Comparison, Decision, Diagnosis, Experiment, TuningBundle

logger = logging.getLogger(__name__)


def package(
    experiment: Experiment,
    decision: Decision,
    *,
    parameters: dict[str, float],
    baseline: dict[str, float],
    metrics: dict[str, float],
    comparisons: tuple[Comparison, ...] = (),
    diagnosis: Diagnosis | None = None,
    motivating_stage: str = "",
) -> TuningBundle:
    clamped = {
        name: clamp(name, float(value))
        for name, value in parameters.items()
        if name in PARAMETER_STAGES
    }
    dropped = sorted(set(parameters) - set(clamped))
    if dropped:
        logger.warning("tuning: bundle drops unknown parameters %s", dropped)
    return TuningBundle(
        bundle_id=TuningBundle.identity(clamped),
        kb_id=experiment.kb_id,
        experiment_id=experiment.experiment_id,
        decision_id=decision.decision_id,
        snapshot_id=experiment.snapshot_id,
        parameters=clamped,
        replaces=dict(baseline),
        metrics=dict(metrics),
        comparisons=tuple(item.as_dict() for item in comparisons),
        gates=tuple(dict(gate) for gate in decision.gates),
        diagnosis_id=diagnosis.diagnosis_id if diagnosis else "",
        motivating_stage=motivating_stage,
        rationale=decision.reason,
    )


def as_config_fragment(bundle: TuningBundle | dict[str, Any]) -> dict[str, Any]:
    if isinstance(bundle, TuningBundle):
        parameters = bundle.parameters
    else:
        parameters = bundle.get("parameters") or bundle.get("values") or {}
    return {
        "search": {"ranking": {name: float(value) for name, value in sorted(parameters.items())}}
    }


def diff(bundle: TuningBundle | dict[str, Any], current: dict[str, float]) -> list[dict[str, Any]]:
    parameters = (
        bundle.parameters if isinstance(bundle, TuningBundle) else bundle.get("parameters") or {}
    )
    changes: list[dict[str, Any]] = []
    for name in sorted(parameters):
        before = current.get(name)
        after = float(parameters[name])
        if before is not None and float(before) == after:
            continue
        changes.append(
            {
                "parameter": name,
                "stage": PARAMETER_STAGES.get(name, "unknown"),
                "from": before,
                "to": after,
            }
        )
    return changes
