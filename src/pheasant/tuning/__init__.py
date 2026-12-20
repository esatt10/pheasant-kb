from __future__ import annotations

from typing import Any

from pheasant.tuning.contracts import (
    Decision,
    Diagnosis,
    Experiment,
    ParameterPoint,
    StageAttribution,
    Trial,
    TuningBundle,
)
from pheasant.tuning.stages import STAGES, attribute, stage_histogram


def run(engine: Any, **kwargs: Any) -> Any:
    from pheasant.tuning.runner import run_tuning

    return run_tuning(engine, **kwargs)


def progress(state: Any, kb_id: str, experiment_id: str | None = None) -> dict[str, Any]:
    from pheasant.tuning import store

    row = (
        store.experiment_status(state, experiment_id)
        if experiment_id
        else (store.active_experiment(state, kb_id) or store.latest_experiment(state, kb_id))
    )
    if row is None:
        return {"status": "none", "experiment_id": "", "phase": "", "progress": None}
    return row


def latest_report(state: Any, kb_id: str) -> dict[str, Any] | None:
    from pheasant.tuning import store

    row = store.latest_experiment(state, kb_id)
    return (row or {}).get("report")


def active_parameters(state: Any, kb_id: str, config: Any = None) -> dict[str, Any]:
    from pheasant.search.ranking import PARAMETER_STAGES, RankingParameters
    from pheasant.tuning import store

    base = RankingParameters.from_config(config) if config is not None else RankingParameters()
    base_values = base.values()
    overlay = store.active_overlay(state, kb_id)
    overlay_values = dict((overlay or {}).get("parameters") or {})

    resolved = (
        base.with_overlay(
            overlay_values, provenance="bundle", bundle_id=str(overlay.get("bundle_id") or "")
        )
        if overlay
        else base
    )
    changes = [
        {
            "parameter": name,
            "stage": PARAMETER_STAGES.get(name, "unknown"),
            "base": base_values.get(name),
            "active": value,
        }
        for name, value in resolved.values().items()
        if base_values.get(name) != value
    ]
    return {
        "provenance": "bundle" if overlay else "config",
        "bundle_id": resolved.bundle_id,
        "values": resolved.values(),
        "base": {
            "values": base_values,
            "source": "config" if config is not None else "defaults",
            "explanation": (
                "The configured floor. Set it in `search.ranking` in the "
                "pheasant.yaml the container mounts, so a deployment's "
                "starting point is version-controlled. A rollback returns "
                "here."
            ),
        },
        "overlay": {
            "values": overlay_values,
            "bundle_id": str((overlay or {}).get("bundle_id") or ""),
            "applied_at": str((overlay or {}).get("applied_at") or ""),
            "applied_by": str((overlay or {}).get("applied_by") or ""),
            "explanation": (
                "A promoted bundle, layered over the base for every replica "
                "reading this /state. Reversible, and durable across restarts "
                "because it is a row rather than process state."
            ),
        },
        "changes": changes,
        "bundle": overlay,
    }


__all__ = [
    "STAGES",
    "Decision",
    "Diagnosis",
    "Experiment",
    "ParameterPoint",
    "StageAttribution",
    "Trial",
    "TuningBundle",
    "active_parameters",
    "attribute",
    "latest_report",
    "progress",
    "run",
    "stage_histogram",
]
