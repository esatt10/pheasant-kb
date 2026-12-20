from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC
from typing import Any

from pheasant import decision
from pheasant.evaluation import candidates as candidate_validation
from pheasant.evaluation import cohorts as cohort_builder
from pheasant.evaluation import gates as gate_checks
from pheasant.evaluation import metrics as metric_functions
from pheasant.evaluation import proof as proof_projection
from pheasant.evaluation import report as report_projection
from pheasant.evaluation import scope as evaluation_scope
from pheasant.evaluation import snapshots as snapshot_builder
from pheasant.evaluation import store as evaluation_store
from pheasant.evaluation import variants as variant_matrix
from pheasant.evaluation.contracts import (
    EVALUATION_SCHEMA_VERSION,
    Cohort,
    CohortPurpose,
    GateResult,
    MetricResult,
    digest,
    utc_now,
)
from pheasant.evaluation.metrics import MetricContext, MetricSet
from pheasant.evaluation.replay import ReplayEngine, VariantReplay
from pheasant.persistence.heartbeat import WARN_EVERY

logger = logging.getLogger(__name__)

EVALUATION_LEASE = "__evaluation__"

PRIMARY_VARIANT = "B5"


@dataclass
class RunOutcome:
    run_id: str
    snapshot_id: str
    status: str
    report: dict[str, Any] = field(default_factory=dict)
    gates: list[GateResult] = field(default_factory=list)
    skipped_reason: str = ""
    attempts: int = 1
    resumed_replays: int = 0

    @property
    def gates_passed(self) -> bool:
        return decision.all_passed(self.gates)


def _owner() -> str:
    import os
    import socket

    return f"{socket.gethostname()}:{os.getpid()}"


class _RunProgress:
    def __init__(self, state: Any, *, heartbeat_seconds: float | None = None):
        self.state = state
        self.run_id: str | None = None
        self.completed_units = 0
        self.total_units = 0
        self.heartbeat_seconds = float(
            heartbeat_seconds
            if heartbeat_seconds is not None
            else evaluation_store.RUN_HEARTBEAT_SECONDS
        )
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def bind(self, run_id: str) -> None:
        self.run_id = run_id
        self._start_heartbeat()

    def plan(self, total_units: int) -> None:
        self.total_units = max(0, int(total_units))

    def advance(self, units: int = 1) -> None:
        self.completed_units += int(units)

    def publish(self, phase: str, detail: str = "", units: int | None = None) -> None:
        if units is not None:
            self.completed_units = int(units)
        if self.run_id is None:
            return
        evaluation_store.heartbeat_run(
            self.state,
            run_id=self.run_id,
            now=utc_now(),
            phase=phase,
            detail=detail or None,
            completed_units=self.completed_units,
            total_units=self.total_units or None,
        )

    def _start_heartbeat(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._beat, name="pheasant-evaluation-heartbeat", daemon=True
        )
        self._thread.start()

    def _beat(self) -> None:
        failures = 0
        while not self._stop.wait(self.heartbeat_seconds):
            if self.run_id is None:
                continue
            try:
                evaluation_store.heartbeat_run(
                    self.state,
                    run_id=self.run_id,
                    now=utc_now(),
                    completed_units=self.completed_units,
                )
            except Exception as exc:  # noqa: BLE001 - retried on the next beat
                failures += 1
                if failures == 1 or failures % WARN_EVERY == 0:
                    logger.warning(
                        "evaluation run %s heartbeat failed (%d in a row): %s",
                        self.run_id,
                        failures,
                        exc,
                    )
                continue
            failures = 0

    def fail(self, error: BaseException) -> None:
        if self.run_id is None:
            return
        try:
            evaluation_store.close_run(
                self.state,
                run_id=self.run_id,
                finished_at=utc_now(),
                status="failed",
                gates_passed=False,
                report={"run_id": self.run_id, "error": f"{type(error).__name__}: {error}"},
                error=f"{type(error).__name__}: {error}"[:2000],
            )
        except Exception:  # noqa: BLE001 - we are already failing
            logger.debug("evaluation: could not record failure", exc_info=True)

    def close(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
            self._thread = None


class EvaluationLease:
    def __init__(
        self,
        state: Any,
        *,
        owner: str | None = None,
        stale_after_seconds: float | None = None,
    ):
        self._lease: Any = None
        self._progress: _RunProgress | None = None
        try:
            from pheasant.sync.locks import SourceLease

            kwargs: dict[str, Any] = {"owner": owner}
            if stale_after_seconds is not None:
                beat = evaluation_store.heartbeat_interval_for(stale_after_seconds)
                kwargs["heartbeat_interval_s"] = beat
                kwargs["stale_after_s"] = max(
                    float(stale_after_seconds), evaluation_store.MINIMUM_RUN_STALE_SECONDS
                )
            self._lease = SourceLease(state, EVALUATION_LEASE, **kwargs)
        except Exception:  # noqa: BLE001 - leases are optional infrastructure
            logger.debug("evaluation: lease unavailable; running unguarded", exc_info=True)

    def __enter__(self) -> bool:
        if self._lease is None:
            return True
        try:
            return bool(self._lease.try_acquire())
        except Exception:  # noqa: BLE001
            logger.warning(
                "evaluation: could not claim the %s lease; running unguarded, so "
                "concurrent replicas may each produce a run",
                EVALUATION_LEASE,
                exc_info=True,
            )
            return True

    def watch(self, progress: _RunProgress) -> None:
        self._progress = progress

    def __exit__(self, exc_type: Any, exc: BaseException | None, _tb: Any) -> None:
        progress = getattr(self, "_progress", None)
        if progress is not None:
            if exc is not None:
                progress.fail(exc)
            progress.close()
        if self._lease is None:
            return
        try:
            self._lease.release()
        except Exception:  # noqa: BLE001
            logger.debug("evaluation: lease release failed", exc_info=True)


def reclaim_interrupted_runs(
    state: Any, kb_id: str, *, stale_after_seconds: float | None = None
) -> list[str]:
    from datetime import datetime, timedelta

    now = datetime.now(UTC)
    window = (
        float(stale_after_seconds)
        if stale_after_seconds is not None
        else evaluation_store.RUN_STALE_SECONDS
    )
    window = max(window, evaluation_store.MINIMUM_RUN_STALE_SECONDS)
    stale_before = (
        (now - timedelta(seconds=window)).isoformat(timespec="seconds").replace("+00:00", "Z")
    )
    try:
        reclaimed = evaluation_store.reclaim_stale_runs(
            state, kb_id, now=utc_now(), stale_before=stale_before
        )
    except Exception:  # noqa: BLE001 - recovery must not break a boot
        logger.debug("evaluation: could not reclaim stale runs", exc_info=True)
        return []
    if reclaimed:
        try:
            from pheasant.sync.locks import release_stale_lease

            release_stale_lease(state, EVALUATION_LEASE, stale_before=stale_before)
        except Exception:  # noqa: BLE001 - leases are optional infrastructure
            logger.debug("evaluation: could not free the evaluation lease", exc_info=True)
    return reclaimed


def _evaluation_digests(settings: Any, policy: proof_projection.ProofPolicy) -> dict[str, Any]:
    return {
        "metric_registry_digest": digest(sorted(m for m, _ in report_projection.HEALTH_VECTOR)),
        "proof_policy_digest": policy.policy_digest,
        "cohort_policy_digest": digest(
            getattr(settings.cohorts, "anchor_minimum_queries", None),
            getattr(settings.cohorts, "rolling_lookback_days", None),
            getattr(settings.cohorts, "holdout_minimum_separation_days", None),
            getattr(settings.cohorts, "maximum_queries_per_cohort", None),
        ),
        "schema_version": EVALUATION_SCHEMA_VERSION,
    }


def resolve_cohorts(state: Any, kb_id: str, settings: Any) -> dict[str, Cohort]:
    out: dict[str, Cohort] = {}
    cohort_settings = settings.cohorts
    cap = int(getattr(cohort_settings, "maximum_queries_per_cohort", 200))

    if cohort_settings.anchor:
        existing = evaluation_store.find_cohort(state, kb_id, CohortPurpose.ANCHOR.value, "anchor")
        anchor = cohort_builder.build_anchor(
            state,
            kb_id,
            minimum_queries=int(cohort_settings.anchor_minimum_queries),
            maximum_queries=cap,
            existing=existing,
        )
        if anchor is not None:
            out["anchor"] = anchor
    if cohort_settings.rolling:
        out["rolling"] = cohort_builder.build_rolling(
            state,
            kb_id,
            lookback_days=int(cohort_settings.rolling_lookback_days),
            maximum_queries=cap,
        )
    if cohort_settings.learned:
        out["learned"] = cohort_builder.build_learned(state, kb_id, maximum_queries=cap)
    if cohort_settings.temporal_holdout:
        out["temporal_holdout"] = cohort_builder.build_temporal_holdout(
            state,
            kb_id,
            minimum_separation_days=float(cohort_settings.holdout_minimum_separation_days),
            maximum_queries=cap,
        )
    if cohort_settings.control:
        out["control"] = cohort_builder.build_control(state, kb_id, maximum_queries=cap)
    if cohort_settings.synthetic_invariants:
        out["invariants"] = cohort_builder.build_synthetic_invariants(state, kb_id)
    return out


def collect_proof(
    state: Any,
    kb_id: str,
    policy: proof_projection.ProofPolicy,
    *,
    before: str | None,
    query_ids: list[str],
) -> list[Any]:
    recorded = evaluation_store.load_proofs(state, kb_id, query_ids=query_ids, before=before)
    derived = proof_projection.project_from_interactions(state, kb_id, policy)
    admitted = proof_projection.project_from_admitted_candidates(state, kb_id, policy)
    wanted = set(query_ids)
    extra = [
        p
        for p in (*derived, *admitted)
        if p.query_id in wanted and (not before or not p.observed_at or p.observed_at <= before)
    ]
    seen = {p.proof_id for p in recorded}
    return [*recorded, *[p for p in extra if p.proof_id not in seen]]


def _variant_metrics(
    ctx: MetricContext, replay: VariantReplay, settings: Any, state: Any
) -> MetricSet:
    out = MetricSet()
    for k in (5, 10):
        out.aggregates.append(metric_functions.result_evidence_coverage(ctx, replay, k))
        out.extend(metric_functions.known_positive_recall(ctx, replay, k))
        out.aggregates.append(metric_functions.known_positive_hit(ctx, replay, k))
        out.aggregates.append(metric_functions.negative_exposure(ctx, replay, k))
    out.extend(metric_functions.known_positive_reciprocal_rank(ctx, replay))
    out.aggregates.append(metric_functions.pairwise_proof_accuracy(ctx, replay))
    out.aggregates.append(metric_functions.latency(ctx, replay))
    if getattr(settings, "retrieval_diagnostics", False):
        for k in (5, 10):
            out.aggregates.append(metric_functions.evidence_discounted_gain(ctx, replay, k))
            out.aggregates.append(metric_functions.arm_contribution(ctx, replay, k))
    if getattr(settings, "binary_preference", False):
        out.aggregates.append(metric_functions.binary_preference(ctx, replay))
    _ = state
    return out


def _attribution_metrics(
    ctx: MetricContext, replays: dict[str, VariantReplay], settings: Any
) -> MetricSet:
    out = MetricSet()
    baseline = replays.get(variant_matrix.CORPUS_BASELINE)
    if baseline is None:
        return out
    kprr = metric_functions.kprr_scorer(ctx)

    for variant_id, replay in sorted(replays.items()):
        parent_id = replay.variant.baseline_variant_id
        if not parent_id or parent_id not in replays:
            continue
        parent = replays[parent_id]
        if variant_id in ("B1", "B5", "B6"):
            out.aggregates.append(
                metric_functions.paired_delta(
                    ctx,
                    "memory_attributable_gain",
                    parent,
                    replay,
                    kprr,
                    label="memory-attributable gain in known-positive reciprocal rank",
                    limitation=(
                        "measured on queries with positive proof only; the metric it is a gain "
                        "*in* is named in the formula and it is not a measure of correctness"
                    ),
                )
            )
            out.aggregates.extend(metric_functions.displacement(ctx, parent, replay, 5))
        elif variant_id in ("B2", "B3", "B4"):
            out.aggregates.append(
                metric_functions.paired_delta(
                    ctx,
                    "steering_lift",
                    parent,
                    replay,
                    kprr,
                    label=f"{replay.variant.label} lift in known-positive reciprocal rank",
                    limitation=(
                        "one steering kind in isolation; kinds can interact, and the sum of the "
                        "three lifts is not the full-memory gain"
                    ),
                )
            )
    _ = settings
    return out


def run_evaluation(
    engine: Any,
    *,
    mode: str = "current_state",
    effective_as_of: str | None = None,
    force: bool = False,
    on_progress: Any = None,
    knowledge_base: str | None = None,
) -> RunOutcome:
    scope = evaluation_scope.scope_for(
        engine.state, knowledge_base, engine.config.knowledge_base_id
    )
    with evaluation_scope.using(scope):
        outcome = _run_scoped(
            engine,
            scope,
            mode=mode,
            effective_as_of=effective_as_of,
            force=force,
            on_progress=on_progress,
        )
    if outcome.skipped_reason != LEASE_HELD:
        try:
            evaluation_store.settle_request(engine.state, scope.kb_id)
        except Exception:  # noqa: BLE001 - the request row is bookkeeping
            logger.debug("evaluation: could not settle the run request", exc_info=True)
    return outcome


LEASE_HELD = "another process holds the evaluation lease"


def _run_scoped(
    engine: Any,
    scope: evaluation_scope.EvaluationScope,
    *,
    mode: str,
    effective_as_of: str | None,
    force: bool,
    on_progress: Any,
) -> RunOutcome:
    config = engine.config
    state = engine.state
    settings = config.evaluation
    kb_id = scope.kb_id
    started_at = utc_now()
    started_clock = time.monotonic()

    stale_window = getattr(settings, "run_stale_seconds", None)
    progress = _RunProgress(
        state, heartbeat_seconds=evaluation_store.heartbeat_interval_for(stale_window)
    )

    def report(phase: str, detail: str = "", *, units: int | None = None) -> None:
        progress.publish(phase, detail, units)
        if on_progress is not None:
            try:
                on_progress(phase, detail)
            except Exception:  # noqa: BLE001 - progress must never fail a run
                logger.debug("evaluation: progress hook failed", exc_info=True)

    if not settings.enabled and not force:
        return RunOutcome(
            run_id="",
            snapshot_id="",
            status="skipped",
            skipped_reason="evaluation.enabled is false; pass force=True to run anyway",
        )

    lease = EvaluationLease(state, stale_after_seconds=stale_window)
    with lease as acquired:
        if not acquired:
            return RunOutcome(
                run_id="",
                snapshot_id="",
                status="skipped",
                skipped_reason=LEASE_HELD,
            )

        report("snapshot")
        policy = proof_projection.ProofPolicy.from_config(settings.proof)
        as_of = effective_as_of if mode == "historical" else None
        manifest = snapshot_builder.build_snapshot(
            state,
            config,
            graph=getattr(engine.graph_builder, "graph", None),
            effective_as_of=as_of,
            evaluation_digests=_evaluation_digests(settings, policy),
        )
        previous = evaluation_store.previous_snapshot(
            state, kb_id, before=manifest.created_at, exclude=manifest.snapshot_id
        )
        evaluation_store.save_snapshot(state, manifest)

        snapshot_gate = gate_checks.evaluate_snapshot(
            manifest, blocking=bool(settings.gates.incomplete_snapshot_blocks_run)
        )
        config_digest = digest(
            policy.policy_digest,
            settings.max_results,
            settings.mode,
            sorted(settings.composite_weights.items()),
        )
        run_id = "run-" + digest(
            kb_id,
            manifest.snapshot_id,
            config_digest,
            mode,
            manifest.effective_as_of if mode == "historical" else None,
        )
        claim = evaluation_store.open_run(
            state,
            run_id=run_id,
            kb_id=kb_id,
            snapshot_id=manifest.snapshot_id,
            started_at=started_at,
            mode=mode,
            config_digest=config_digest,
            owner=_owner(),
        )
        if not claim["claimed"]:
            settled = evaluation_store.load_report(state, run_id) or {}
            return RunOutcome(
                run_id=run_id,
                snapshot_id=manifest.snapshot_id,
                status="skipped",
                report=settled,
                gates=_stored_gates(settled),
                skipped_reason=(
                    f"this batch already {claim['previous_status']}; its report is unchanged "
                    "because nothing the run id covers has moved"
                ),
                attempts=int(claim["attempts"]),
            )
        progress.bind(run_id)
        lease.watch(progress)
        checkpoints = (
            evaluation_store.load_replay_checkpoints(state, run_id) if claim["resumed"] else {}
        )
        if claim["resumed"]:
            logger.info(
                "evaluation: resuming %s (attempt %s, was %s) with %s replay checkpoint(s)",
                run_id,
                claim["attempts"],
                claim["previous_status"],
                len(checkpoints),
            )
            report(
                "resuming",
                f"attempt {claim['attempts']}; {len(checkpoints)} replay(s) already done",
            )
        if not snapshot_gate.passed:
            outcome = RunOutcome(
                run_id=run_id,
                snapshot_id=manifest.snapshot_id,
                status="invalid",
                gates=[snapshot_gate],
                skipped_reason=snapshot_gate.detail,
            )
            evaluation_store.close_run(
                state,
                run_id=run_id,
                finished_at=utc_now(),
                status="invalid",
                gates_passed=False,
                report={"run_id": run_id, "gates": [snapshot_gate.as_dict()]},
            )
            evaluation_store.clear_replay_checkpoints(state, run_id)
            return outcome

        report("cohorts")
        cohorts = resolve_cohorts(state, kb_id, settings)
        for cohort in cohorts.values():
            evaluation_store.save_cohort(state, cohort)

        report("proof")
        all_query_ids = sorted({qid for c in cohorts.values() for qid in c.query_ids})
        before = manifest.effective_as_of if mode == "historical" else None
        proofs = collect_proof(state, kb_id, policy, before=before, query_ids=all_query_ids)
        evidence = proof_projection.aggregate(proofs, policy)

        report("variants")
        pending = candidate_validation.load_candidates(state)
        shadow_candidate_ids = candidate_validation.shadow_ids(pending)
        matrix = variant_matrix.selected_matrix(
            settings.variants, candidate_ids=shadow_candidate_ids
        )

        report("replay")
        searcher = _replay_searcher(engine)
        replay_engine = ReplayEngine(
            searcher,
            kb_id,
            graph=getattr(engine.graph_builder, "graph", None),
            security=config.security,
            max_results=int(settings.max_results),
            mode=str(settings.mode),
            shadow=pending,
            source_names=scope.source_names,
            exclude_sources=scope.exclude_sources,
        )
        budget = int(settings.maximum_queries_per_run)
        deadline = float(settings.maximum_runtime_seconds)
        replays: dict[str, dict[str, VariantReplay]] = {}
        truncated: dict[str, int] = {}
        spent = 0
        resumed_pairs = 0
        planned = [
            (cohort_name, cohort, variant)
            for cohort_name, cohort in cohorts.items()
            for variant in matrix
        ]
        progress.plan(len(planned))
        by_cohort: dict[str, dict[str, VariantReplay]] = {name: {} for name in cohorts}
        for cohort_name, cohort, variant in planned:
            key = (cohort_name, variant.variant_id)
            checkpoint = checkpoints.get(key)
            if checkpoint is not None:
                by_cohort[cohort_name][variant.variant_id] = VariantReplay.from_dict(
                    variant, checkpoint
                )
                resumed_pairs += 1
                progress.advance()
                report("replay", f"{cohort_name}/{variant.variant_id} (checkpointed)")
                continue
            if spent >= budget or (time.monotonic() - started_clock) > deadline:
                truncated[f"{cohort_name}:{variant.variant_id}"] = cohort.query_count
                continue
            report("replay", f"{cohort_name}/{variant.variant_id}")
            pair_started = time.monotonic()
            replayed = replay_engine.replay_variant(cohort, variant)
            by_cohort[cohort_name][variant.variant_id] = replayed
            spent += cohort.query_count
            progress.advance()
            evaluation_store.save_replay_checkpoint(
                state,
                run_id=run_id,
                kb_id=kb_id,
                cohort_id=cohort.cohort_id,
                cohort_name=cohort_name,
                variant_id=variant.variant_id,
                completed_at=utc_now(),
                query_count=cohort.query_count,
                failure_count=len(replayed.failures),
                duration_ms=(time.monotonic() - pair_started) * 1000.0,
                payload=replayed.as_dict(),
            )
        replays = by_cohort

        report("metrics")
        results: list[MetricResult] = []
        per_query: list[MetricResult] = []
        cohort_results: dict[str, MetricSet] = {}
        for cohort_name, cohort in cohorts.items():
            if cohort_name == "invariants" or not replays.get(cohort_name):
                continue
            ctx = MetricContext(
                snapshot_id=manifest.snapshot_id,
                cohort=cohort,
                policy=policy,
                evidence=evidence,
                max_per_query_results=int(settings.maximum_stored_per_query_results),
            )
            collected = MetricSet()
            if cohort_name == "anchor":
                collected.aggregates.append(metric_functions.query_evidence_coverage(ctx))
                collected.aggregates.append(metric_functions.proof_conflict_rate(ctx))
                collected.aggregates.extend(metric_functions.index_completeness(ctx, state))
                collected.aggregates.append(metric_functions.growth(ctx, state))
            for variant_id, replay in replays[cohort_name].items():
                collected.extend(_variant_metrics(ctx, replay, settings, state))
                _ = variant_id
            collected.extend(_attribution_metrics(ctx, replays[cohort_name], settings))
            cohort_results[cohort_name] = collected
            results.extend(collected.aggregates)
            per_query.extend(collected.per_query)

        learned_gain = _gain(cohort_results.get("learned"), PRIMARY_VARIANT)
        holdout_gain = _gain(cohort_results.get("temporal_holdout"), PRIMARY_VARIANT)
        if learned_gain is not None:
            learned_gain = _relabel(learned_gain, "learned_query_gain")
            results.append(learned_gain)
        if holdout_gain is not None:
            holdout_gain = _relabel(holdout_gain, "future_query_generalization")
            results.append(holdout_gain)
        if learned_gain is not None and holdout_gain is not None:
            results.append(metric_functions.generalization_gap(learned_gain, holdout_gain))

        control_metric = None
        control_replays = replays.get("control") or {}
        steering_baseline = "B1" if "B1" in control_replays else variant_matrix.CORPUS_BASELINE
        if steering_baseline in control_replays and PRIMARY_VARIANT in control_replays:
            control_ctx = MetricContext(
                snapshot_id=manifest.snapshot_id,
                cohort=cohorts["control"],
                policy=policy,
                evidence=evidence,
                max_per_query_results=int(settings.maximum_stored_per_query_results),
            )
            control_metric = metric_functions.control_regression(
                control_ctx,
                control_replays[steering_baseline],
                control_replays[PRIMARY_VARIANT],
                tolerance=float(settings.gates.control_regression_tolerance),
            )
            results.append(control_metric)

        report("gates")
        run_gates: list[GateResult] = [snapshot_gate]
        invariant_replays = replays.get("invariants") or {}
        if PRIMARY_VARIANT in invariant_replays:
            run_gates.extend(
                gate_checks.evaluate_invariants(
                    cohorts["invariants"],
                    invariant_replays[PRIMARY_VARIANT],
                    acl_enforced=bool(getattr(config.security, "acl_enforced", False)),
                )
            )
        anchor_replays = replays.get("anchor") or {}
        if variant_matrix.CORPUS_BASELINE in anchor_replays and PRIMARY_VARIANT in anchor_replays:
            anchor_ctx = MetricContext(
                snapshot_id=manifest.snapshot_id,
                cohort=cohorts["anchor"],
                policy=policy,
                evidence=evidence,
            )
            run_gates.append(
                gate_checks.evaluate_known_positive_exclusion(
                    anchor_ctx,
                    anchor_replays[variant_matrix.CORPUS_BASELINE],
                    anchor_replays[PRIMARY_VARIANT],
                )
            )
        negative_gate = gate_checks.evaluate_negative_exposure_increase(
            _named(cohort_results.get("anchor"), "negative_exposure_at_5", "B0"),
            _named(cohort_results.get("anchor"), "negative_exposure_at_5", PRIMARY_VARIANT),
            tolerance=float(settings.gates.negative_exposure_increase_tolerance),
        )
        run_gates.append(negative_gate)
        if control_metric is not None:
            run_gates.append(
                gate_checks.evaluate_control_regression(
                    control_metric, tolerance=float(settings.gates.control_regression_tolerance)
                )
            )

        report("report")
        sufficiency = proof_projection.assess_sufficiency(
            policy,
            eligible_query_ids=list(cohorts["anchor"].query_ids) if "anchor" in cohorts else [],
            evidence=evidence,
            proofs=proofs,
        )
        decisions = _validate_candidates(
            pending,
            settings=settings,
            gates=run_gates,
            holdout_gain=holdout_gain,
            learned_gain=learned_gain,
            control_metric=control_metric,
            negative_gate=negative_gate,
            holdout_cohort=cohorts.get("temporal_holdout"),
        )
        applied = candidate_validation.apply_decisions(
            engine,
            decisions,
            enabled=bool(settings.promotion.enabled) and gate_checks.all_passed(run_gates),
            admit=_admit_hook(),
        )

        published = [result for result in results if not result.validate()]
        rejected = [
            {"metric_id": result.metric_id, "problems": result.validate()}
            for result in results
            if result.validate()
        ]
        for result in rejected:
            logger.warning("evaluation: refusing to publish %s: %s", result["metric_id"], result)

        payload = _build_report(
            run_id=run_id,
            manifest=manifest,
            previous=previous,
            mode=mode,
            cohorts=cohorts,
            replays=replays,
            results=published,
            per_query=per_query,
            gates=run_gates,
            sufficiency=sufficiency,
            decisions=applied,
            settings=settings,
            policy=policy,
            truncated=truncated,
            rejected_metrics=rejected,
            runtime={
                "seconds": round(time.monotonic() - started_clock, 3),
                "queries_replayed": spent,
                "variants": [variant.variant_id for variant in matrix],
            },
        )
        report("persisting")
        evaluation_store.save_metrics(state, run_id, kb_id, [*published, *per_query])
        finished = utc_now()
        status = "completed" if not truncated else "truncated"
        payload["run_identity"]["attempts"] = claim["attempts"]
        payload["run_identity"]["resumed_replays"] = resumed_pairs
        evaluation_store.close_run(
            state,
            run_id=run_id,
            finished_at=finished,
            status=status,
            gates_passed=gate_checks.all_passed(run_gates),
            report=payload,
        )
        evaluation_store.clear_replay_checkpoints(state, run_id)
        if on_progress is not None:
            try:
                on_progress("done", status)
            except Exception:  # noqa: BLE001 - progress must never fail a run
                logger.debug("evaluation: progress hook failed", exc_info=True)
        return RunOutcome(
            run_id=run_id,
            snapshot_id=manifest.snapshot_id,
            status=status,
            report=payload,
            gates=run_gates,
            attempts=int(claim["attempts"]),
            resumed_replays=resumed_pairs,
        )


def _stored_gates(report: dict[str, Any]) -> list[GateResult]:
    out: list[GateResult] = []
    for gate in report.get("gates") or []:
        if not isinstance(gate, dict):
            continue
        try:
            out.append(
                GateResult(
                    gate_id=str(gate.get("gate_id") or ""),
                    passed=bool(gate.get("passed")),
                    observed=float(gate.get("observed") or 0.0),
                    maximum=float(gate.get("maximum") or 0.0),
                    detail=str(gate.get("detail") or ""),
                    evidence=dict(gate.get("evidence") or {}),
                )
            )
        except (TypeError, ValueError):
            logger.debug("evaluation: unreadable stored gate %r", gate, exc_info=True)
    return out


def _replay_searcher(engine: Any, ranking: Any = None) -> Any:
    from pheasant.search.hybrid import HybridSearch
    from pheasant.search.ranking import resolver_for
    from pheasant.search.text_store import SearchStore

    config = engine.config
    return HybridSearch(
        SearchStore(engine.state, ranking=ranking or resolver_for(config, engine.state)),
        vector=engine.vector_searcher(),
        node_index=getattr(engine, "node_index", None),
        wasm_relationship_search=config.search.wasm_relationship_search,
        steering_enabled=True,
        default_memory_policy=config.memory.default_policy,
        usage_tracking=False,
    )


def _admit_hook() -> Any:
    try:
        from pheasant.artifacts.formation import admit

        return admit
    except Exception:  # noqa: BLE001 - formation is optional
        return None


def _gain(metrics: MetricSet | None, variant_id: str) -> MetricResult | None:
    if metrics is None:
        return None
    return metrics.by_id("memory_attributable_gain", variant_id)


def _named(metrics: MetricSet | None, metric_id: str, variant_id: str) -> Any:
    if metrics is None:
        return None
    return metrics.by_id(metric_id, variant_id)


def _relabel(result: MetricResult, metric_id: str) -> MetricResult:
    from dataclasses import replace

    limitation = (
        "recall of learned experience: these queries produced the evidence the intervention "
        "was derived from, so this is not evidence of generalization"
        if metric_id == "learned_query_gain"
        else "measured on later queries that contributed no evidence to the intervention"
    )
    return replace(result, metric_id=metric_id, does_not_support=limitation)


def _validate_candidates(
    pending: list[dict[str, Any]],
    *,
    settings: Any,
    gates: list[GateResult],
    holdout_gain: MetricResult | None,
    learned_gain: MetricResult | None,
    control_metric: MetricResult | None,
    negative_gate: GateResult | None,
    holdout_cohort: Cohort | None,
) -> list[candidate_validation.CandidateDecision]:
    replayable = set(candidate_validation.shadow_ids(pending))
    independent = set(holdout_cohort.query_ids) if holdout_cohort else set()
    return [
        candidate_validation.validate(
            candidate,
            settings=settings.promotion,
            gates=gates,
            holdout_gain=holdout_gain,
            learned_gain=learned_gain,
            control_regression=control_metric,
            negative_exposure_gate=negative_gate,
            shadow_replayable=str(candidate.get("id") or "") in replayable,
            independent_query_ids=independent,
        )
        for candidate in pending
    ]


def _build_report(
    *,
    run_id: str,
    manifest: Any,
    previous: Any,
    mode: str,
    cohorts: dict[str, Cohort],
    replays: dict[str, dict[str, VariantReplay]],
    results: list[MetricResult],
    per_query: list[MetricResult],
    gates: list[GateResult],
    sufficiency: Any,
    decisions: list[dict[str, Any]],
    settings: Any,
    policy: Any,
    truncated: dict[str, int],
    rejected_metrics: list[dict[str, Any]],
    runtime: dict[str, Any],
) -> dict[str, Any]:
    failures = {
        f"{cohort_name}:{variant_id}": dict(replay.failures)
        for cohort_name, per_variant in replays.items()
        for variant_id, replay in per_variant.items()
        if replay.failures
    }
    return {
        "schema_version": EVALUATION_SCHEMA_VERSION,
        "run_identity": {
            "run_id": run_id,
            "snapshot_id": manifest.snapshot_id,
            "mode": mode,
            "effective_as_of": manifest.effective_as_of,
            "proof_policy_digest": policy.policy_digest,
            "primary_variant": PRIMARY_VARIANT,
            "baseline_variant": variant_matrix.CORPUS_BASELINE,
        },
        "snapshot_integrity": {
            "complete": manifest.complete,
            "incomplete_sections": list(manifest.incomplete),
            "manifest": manifest.as_dict(),
        },
        "evidence_coverage": sufficiency.as_dict(),
        "health_vector": report_projection.health_vector(
            results,
            primary_variant=PRIMARY_VARIANT,
            cohort_id=getattr(cohorts.get("anchor"), "cohort_id", None),
        ),
        "classification_breakdown": report_projection.classification_breakdown(results),
        "baseline_comparison": [
            result.as_dict()
            for result in results
            if result.metric_id
            in {
                "memory_attributable_gain",
                "steering_lift",
                "displacement_at_5",
                "positive_displacement_at_5",
            }
        ],
        "memory_attribution": [
            result.as_dict() for result in results if result.metric_id == "steering_lift"
        ],
        "generalization": {
            "learned": next(
                (r.as_dict() for r in results if r.metric_id == "learned_query_gain"), None
            ),
            "temporal_holdout": next(
                (r.as_dict() for r in results if r.metric_id == "future_query_generalization"), None
            ),
            "gap": next(
                (r.as_dict() for r in results if r.metric_id == "generalization_gap"), None
            ),
            "note": (
                "learned-cohort performance is recall of the experience that created the "
                "intervention and is never reported as generalization"
            ),
        },
        "controls_and_regressions": next(
            (r.as_dict() for r in results if r.metric_id == "control_regression_rate"), None
        ),
        "gates": [gate.as_dict() for gate in gates],
        "optional_diagnostics": {
            "retrieval_diagnostics_enabled": bool(settings.retrieval_diagnostics),
            "binary_preference_enabled": bool(settings.binary_preference),
            "note": ("diagnostics are corpus-relative and are never a factual-accuracy claim"),
        },
        "candidate_decisions": decisions,
        "composite": report_projection.composite(results, dict(settings.composite_weights)),
        "limitations": {
            "unjudged_share": next(
                (
                    1.0 - (r.value or 0.0)
                    for r in results
                    if r.metric_id == "result_evidence_coverage_at_5"
                ),
                None,
            ),
            "failed_queries": failures,
            "truncated_replays": truncated,
            "metrics_withheld": rejected_metrics,
        },
        "longitudinal": {
            "previous_snapshot_id": getattr(previous, "snapshot_id", None),
            "snapshot_diff": manifest.differences(previous)
            if previous is not None
            else ["initial"],
            "material_change": snapshot_builder.material_change(previous, manifest),
        },
        "explanations": {
            "end_user": report_projection.end_user_explanation(
                results,
                gates,
                baseline_variant=variant_matrix.CORPUS_BASELINE,
                treatment_variant=PRIMARY_VARIANT,
                cohort_id=getattr(cohorts.get("anchor"), "cohort_id", None),
            ),
            "agent": report_projection.agent_explanation(
                results,
                gates,
                snapshot_id=manifest.snapshot_id,
                baseline_variant=variant_matrix.CORPUS_BASELINE,
                treatment_variant=PRIMARY_VARIANT,
                sufficiency=sufficiency.as_dict(),
                allowed_actions=_allowed_actions(gates, settings),
            ),
            "developer": report_projection.developer_explanation(
                results,
                per_query,
                snapshot_diff=(
                    manifest.differences(previous) if previous is not None else ["initial"]
                ),
                cohorts={
                    name: {
                        "cohort_id": cohort.cohort_id,
                        "purpose": cohort.purpose,
                        "query_count": cohort.query_count,
                        "frozen": cohort.frozen,
                    }
                    for name, cohort in cohorts.items()
                },
                replay_failures=failures,
                runtime=runtime,
                versions={
                    "schema_version": EVALUATION_SCHEMA_VERSION,
                    "proof_policy_digest": policy.policy_digest,
                    "metric_registry_digest": manifest.evaluation.get("metric_registry_digest"),
                },
            ),
        },
    }


def _allowed_actions(gates: list[GateResult], settings: Any) -> list[str]:
    if not gate_checks.all_passed(gates):
        return ["inspect_gate_failures", "read_developer_explanation"]
    actions = ["read_report", "compare_with_previous_snapshot", "inspect_candidate_decisions"]
    if settings.promotion.enabled:
        actions.append("promote_validated_candidates")
    else:
        actions.append("request_operator_review_of_candidates")
    return actions
