from __future__ import annotations

import logging
from typing import Any

from pheasant.tuning.contracts import Decision, Diagnosis, Experiment, Trial, TuningBundle
from pheasant.tuning.store import PRIMARY_METRIC

logger = logging.getLogger(__name__)

MLRUNS_SUBDIR = "mlruns"


class TrackingSink:
    name = "null"

    def start_experiment(self, experiment: Experiment, space: dict[str, Any]) -> None: ...

    def log_diagnosis(self, experiment: Experiment, diagnosis: Diagnosis) -> None: ...

    def log_trial(self, experiment: Experiment, trial: Trial, cold_ref: str = "") -> None: ...

    def log_decision(self, experiment: Experiment, decision: Decision) -> None: ...

    def log_bundle(self, experiment: Experiment, bundle: TuningBundle) -> None: ...

    def finish(self, experiment: Experiment, status: str) -> None: ...


class NullSink(TrackingSink): ...


class StateSink(TrackingSink):
    name = "state"

    def __init__(self, state: Any, kb_id: str, exports_path: Any = None):
        self.state = state
        self.kb_id = kb_id
        self.exports_path = exports_path

    def log_trial(self, experiment: Experiment, trial: Trial, cold_ref: str = "") -> None:
        from pheasant.tuning import store

        store.save_trial(self.state, trial, self.kb_id, cold_ref=cold_ref)

    def log_decision(self, experiment: Experiment, decision: Decision) -> None:
        from pheasant.tuning import store

        store.save_decision(self.state, decision, self.kb_id)

    def log_bundle(self, experiment: Experiment, bundle: TuningBundle) -> None:
        from pheasant.tuning import store

        store.save_bundle(self.state, bundle)


class MlflowSink(TrackingSink):
    name = "mlflow"

    def __init__(
        self,
        *,
        tracking_uri: str = "",
        experiment_name: str = "pheasant-retrieval-tuning",
        exports_path: Any = None,
        tags: dict[str, str] | None = None,
    ):
        self._mlflow: Any = None
        self._parent: Any = None
        self._tags = dict(tags or {})
        self._experiment_name = experiment_name
        try:
            import mlflow  # noqa: PLC0415 - optional extra, imported on use
        except ImportError:
            logger.warning(
                "tuning: tracking.backend is 'mlflow' but mlflow is not installed; "
                "install the [tuning] extra. The batch will run and its results are "
                "still written to /state -- only the mirror is missing."
            )
            return
        uri = tracking_uri
        if not uri and exports_path:
            from pathlib import Path

            from pheasant.tuning.store import COLD_SUBDIR

            root = Path(exports_path) / COLD_SUBDIR / MLRUNS_SUBDIR
            root.mkdir(parents=True, exist_ok=True)
            uri = root.resolve().as_uri()
        if uri:
            mlflow.set_tracking_uri(uri)
        self._mlflow = mlflow

    def _safe(self, what: str, fn: Any) -> None:
        if self._mlflow is None:
            return
        try:
            fn()
        except Exception:  # noqa: BLE001 - a mirror must never fail a batch
            logger.warning("tuning: mlflow %s failed; results are still in /state", what)
            logger.debug("tuning: mlflow %s traceback", what, exc_info=True)

    def start_experiment(self, experiment: Experiment, space: dict[str, Any]) -> None:
        def run() -> None:
            self._mlflow.set_experiment(self._experiment_name)
            self._parent = self._mlflow.start_run(
                run_name=experiment.experiment_id,
                tags={
                    "pheasant.kb_id": experiment.kb_id,
                    "pheasant.snapshot_id": experiment.snapshot_id,
                    "pheasant.space_digest": experiment.space_digest,
                    "pheasant.plane": "tuning",
                    **self._tags,
                },
            )
            self._mlflow.log_params(
                {f"baseline.{k}": v for k, v in experiment.baseline_point.values.items()}
            )
            self._mlflow.log_params({f"budget.{k}": v for k, v in experiment.budget.items()})
            self._mlflow.log_dict(space, "parameter_space.json")

        self._safe("start_run", run)

    def log_diagnosis(self, experiment: Experiment, diagnosis: Diagnosis) -> None:
        def run() -> None:
            self._mlflow.log_dict(diagnosis.as_dict(), "diagnosis.json")
            for stage, count in (diagnosis.histogram.get("counts") or {}).items():
                self._mlflow.log_metric(f"diagnosis.{stage}", float(count))

        self._safe("log_diagnosis", run)

    def log_trial(self, experiment: Experiment, trial: Trial, cold_ref: str = "") -> None:
        def run() -> None:
            with self._mlflow.start_run(run_name=trial.trial_id, nested=True):
                self._mlflow.log_params(trial.proposal.point.values)
                self._mlflow.set_tags(
                    {
                        "pheasant.cohort": trial.cohort_name,
                        "pheasant.cost_class": trial.proposal.cost_class,
                        "pheasant.motivating_stage": trial.proposal.motivating_stage,
                        "pheasant.generation": str(trial.proposal.generation),
                        "pheasant.delta": trial.proposal.point.describe_delta(),
                        "pheasant.cold_ref": cold_ref,
                        "pheasant.rationale": trial.proposal.rationale[:480],
                    }
                )
                self._mlflow.log_metrics({k: float(v) for k, v in trial.metrics.items()})
                self._mlflow.log_metrics(
                    {
                        "evaluated_queries": float(trial.evaluated_queries),
                        "excluded_queries": float(trial.excluded_queries),
                        "searches": float(trial.searches),
                        "duration_ms": float(trial.duration_ms),
                    }
                )

        self._safe("log_trial", run)

    def log_decision(self, experiment: Experiment, decision: Decision) -> None:
        def run() -> None:
            self._mlflow.log_dict(decision.as_dict(), "decision.json")
            self._mlflow.set_tags(
                {
                    "pheasant.outcome": decision.outcome,
                    "pheasant.gates_passed": str(decision.gates_passed),
                    "pheasant.reason": decision.reason[:480],
                }
            )

        self._safe("log_decision", run)

    def log_bundle(self, experiment: Experiment, bundle: TuningBundle) -> None:
        def run() -> None:
            self._mlflow.log_dict(bundle.as_dict(), "bundle.json")
            self._mlflow.log_dict(
                {"search": {"ranking": bundle.parameters}}, "pheasant.ranking.yaml.json"
            )
            self._mlflow.set_tag("pheasant.bundle_id", bundle.bundle_id)
            if bundle.metrics.get(PRIMARY_METRIC) is not None:
                self._mlflow.log_metric(
                    f"bundle.{PRIMARY_METRIC}", float(bundle.metrics[PRIMARY_METRIC])
                )

        self._safe("log_bundle", run)

    def finish(self, experiment: Experiment, status: str) -> None:
        def run() -> None:
            self._mlflow.set_tag("pheasant.status", status)
            if self._parent is not None:
                self._mlflow.end_run(status="FINISHED" if status == "completed" else "FAILED")
                self._parent = None

        self._safe("end_run", run)


class CompositeSink(TrackingSink):
    name = "composite"

    def __init__(self, sinks: list[TrackingSink]):
        self.sinks = [sink for sink in sinks if sink is not None]

    def _fan(self, method: str, *args: Any, **kwargs: Any) -> None:
        for sink in self.sinks:
            try:
                getattr(sink, method)(*args, **kwargs)
            except Exception:  # noqa: BLE001
                logger.warning("tuning: sink %s.%s failed", sink.name, method, exc_info=True)

    def start_experiment(self, experiment: Experiment, space: dict[str, Any]) -> None:
        self._fan("start_experiment", experiment, space)

    def log_diagnosis(self, experiment: Experiment, diagnosis: Diagnosis) -> None:
        self._fan("log_diagnosis", experiment, diagnosis)

    def log_trial(self, experiment: Experiment, trial: Trial, cold_ref: str = "") -> None:
        self._fan("log_trial", experiment, trial, cold_ref)

    def log_decision(self, experiment: Experiment, decision: Decision) -> None:
        self._fan("log_decision", experiment, decision)

    def log_bundle(self, experiment: Experiment, bundle: TuningBundle) -> None:
        self._fan("log_bundle", experiment, bundle)

    def finish(self, experiment: Experiment, status: str) -> None:
        self._fan("finish", experiment, status)


def sink_for(config: Any, state: Any) -> CompositeSink:
    kb_id = str(getattr(config, "knowledge_base_id", "") or "")
    exports = getattr(getattr(config, "pheasant", None), "exports_path", None)
    sinks: list[TrackingSink] = [StateSink(state, kb_id, exports_path=exports)]

    tracking = getattr(getattr(config, "tuning", None), "tracking", None)
    backend = str(getattr(tracking, "backend", "off") or "off")
    if backend == "mlflow":
        sinks.append(
            MlflowSink(
                tracking_uri=str(getattr(tracking, "tracking_uri", "") or ""),
                experiment_name=str(
                    getattr(tracking, "experiment_name", "") or "pheasant-retrieval-tuning"
                ),
                exports_path=exports,
                tags={"pheasant.kb_id": kb_id},
            )
        )
    elif backend not in ("off", "state"):
        logger.warning(
            "tuning: unknown tracking backend %r; results are written to /state as always",
            backend,
        )
    return CompositeSink(sinks)
