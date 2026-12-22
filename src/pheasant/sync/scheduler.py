from __future__ import annotations

import logging
import threading
import time
from typing import TYPE_CHECKING, Any

from pheasant.config.schema import PheasantConfig

if TYPE_CHECKING:
    from pheasant.sync.engine import SyncEngine

logger = logging.getLogger(__name__)


class SchedulerService:
    def __init__(
        self,
        engine: SyncEngine,
        config: PheasantConfig | None = None,
        *,
        interval_seconds: float | None = None,
        enabled: bool | None = None,
        sync_lock: threading.Lock | None = None,
        log_upkeep: bool = True,
        jobs: Any = None,
    ) -> None:
        self.engine = engine
        self.jobs = jobs
        resolved = config if config is not None else getattr(engine, "config", None)
        settings = getattr(getattr(resolved, "sync", None), "scheduler", None)
        if interval_seconds is None:
            interval_seconds = getattr(settings, "interval_seconds", 900)
        if enabled is None:
            enabled = getattr(settings, "enabled", True)
        self.interval_seconds = float(interval_seconds)
        self.enabled = bool(enabled)
        self._sync_lock = sync_lock or threading.Lock()
        self.log_upkeep = bool(log_upkeep)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.upkeep: list[Any] = []
        self._last_evaluation: float = 0.0

    def _log_upkeep(self) -> None:
        if not self.log_upkeep:
            return
        try:
            from pheasant.sync.log_queue import (
                handle_batch,
                log_queue_from_config,
                publish_depth,
                run_log_maintenance,
            )
            from pheasant.sync.queue import drain

            config, state = self.engine.config, self.engine.state
            queue = log_queue_from_config(config, state)
            if queue is not None:
                drain(queue, lambda task: handle_batch(state, task), max_tasks=200)
                publish_depth(queue)
            run_log_maintenance(state, config)
        except Exception:  # noqa: BLE001 - telemetry must never break the beat
            logger.debug("Observation-ledger upkeep failed", exc_info=True)

    def _request_ledger_upkeep(self) -> None:
        try:
            from pheasant.sync.request_ledger import prune

            prune(self.engine.state)
        except Exception:  # noqa: BLE001 - upkeep must never break the beat
            logger.debug("Sync request ledger upkeep failed", exc_info=True)

    def _gap_upkeep(self) -> None:
        from pheasant.artifacts import gaps

        config = self.engine.config
        if not gaps.enabled(config):
            return
        now = time.monotonic()
        if now - getattr(self, "_gaps_at", -1e9) < float(config.memory.gaps.scan_interval_seconds):
            return
        self._gaps_at = now
        try:
            report = gaps.scan(
                config,
                self.engine.state,
                config.knowledge_base_id,
                searcher=self.engine.region_searcher(),
            )
        except Exception:  # noqa: BLE001 - upkeep must never break the beat
            logger.warning("Knowledge gaps scan failed", exc_info=True)
            return
        if report.created or report.reopened:
            logger.info(
                "Knowledge gaps: %s new, %s reopened from %s ask(s)",
                report.created,
                report.reopened,
                report.asks,
            )

    def _evaluation_upkeep(self) -> None:
        config = self.engine.config
        settings = getattr(config, "evaluation", None)
        if settings is None:
            return
        self._evaluation_requests(settings)
        if not settings.enabled:
            return
        try:
            from pheasant.evaluation.runner import reclaim_interrupted_runs

            reclaim_interrupted_runs(
                self.engine.state,
                config.knowledge_base_id,
                stale_after_seconds=settings.run_stale_seconds,
            )
        except Exception:  # noqa: BLE001 - recovery must never break the beat
            logger.debug("Evaluation reclamation failed", exc_info=True)
        if not settings.on_material_snapshot:
            return
        now = time.monotonic()
        if self._last_evaluation and (now - self._last_evaluation) < float(
            settings.minimum_interval_seconds
        ):
            return
        try:
            from pheasant.evaluation import runner as evaluation_runner
            from pheasant.evaluation import snapshots as evaluation_snapshots
            from pheasant.evaluation import store as evaluation_store

            state = self.engine.state
            manifest = evaluation_snapshots.build_snapshot(
                state,
                config,
                graph=getattr(self.engine.graph_builder, "graph", None),
            )
            if evaluation_store.load_snapshot(state, manifest.snapshot_id) is not None:
                return
            previous = evaluation_store.previous_snapshot(
                state,
                config.knowledge_base_id,
                before=manifest.created_at,
                exclude=manifest.snapshot_id,
            )
            changed = evaluation_snapshots.material_change(previous, manifest)
            if not changed:
                return
            self._last_evaluation = now
            outcome = evaluation_runner.run_evaluation(self.engine)
            if outcome.status == "skipped":
                logger.debug("Evaluation skipped: %s", outcome.skipped_reason)
            else:
                logger.info(
                    "Evaluation run %s finished (%s); gates %s",
                    outcome.run_id,
                    outcome.status,
                    "passed" if outcome.gates_passed else "FAILED",
                )
        except Exception:  # noqa: BLE001 - measurement must never break the beat
            logger.debug("Evaluation upkeep failed", exc_info=True)

    def _evaluation_requests(self, settings: Any) -> None:
        try:
            from pheasant.evaluation import runner as evaluation_runner
            from pheasant.evaluation import store as evaluation_store
            from pheasant.evaluation.contracts import utc_now

            state = self.engine.state
            pending = evaluation_store.pending_requests(state)
        except Exception:  # noqa: BLE001 - upkeep must never break the beat
            logger.debug("Evaluation requests could not be read", exc_info=True)
            return
        if not pending:
            return
        window = getattr(settings, "run_stale_seconds", None)
        stale = max(
            float(window or evaluation_store.RUN_STALE_SECONDS),
            float(evaluation_store.MINIMUM_RUN_STALE_SECONDS),
        )
        cutoff = _iso_seconds_ago(stale)
        for request in pending:
            kb_id = str(request["kb_id"])
            try:
                evaluation_runner.reclaim_interrupted_runs(
                    state, kb_id, stale_after_seconds=settings.run_stale_seconds
                )
                if evaluation_store.active_run(state, kb_id) is not None:
                    continue
                if str(request.get("requested_at") or "") > cutoff:
                    continue
                evaluation_store.note_attempt(state, kb_id)
                outcome = evaluation_runner.run_evaluation(
                    self.engine,
                    mode=str(request.get("mode") or "current_state"),
                    effective_as_of=request.get("as_of"),
                    force=True,
                    knowledge_base=kb_id,
                )
                logger.info(
                    "Requested evaluation for %s finished (%s) at %s",
                    kb_id,
                    outcome.status,
                    utc_now(),
                )
            except Exception as exc:  # noqa: BLE001 - one request must not stop the rest
                logger.warning("Requested evaluation for %s failed: %s", kb_id, exc)
                try:
                    evaluation_store.note_attempt(state, kb_id, str(exc), count=False)
                except Exception:  # noqa: BLE001
                    logger.debug("Could not record the failed attempt", exc_info=True)

    def _scheduled_sync(self) -> list[Any]:
        if self.jobs is None:
            return self.engine.sync_all("incremental", scheduled=True)
        from pheasant.sync.background_jobs import run_sync_job
        from pheasant.sync.pipeline import beat_sources, default_interval

        state = getattr(self.engine, "state", None)
        default = default_interval(getattr(self.engine, "config", None), state)
        sources = self.engine.enabled_sources()
        names = [s.name for s in beat_sources(sources, state, default_interval=default)]
        return run_sync_job(
            self.jobs,
            "Scheduled sync",
            names,
            lambda progress: self.engine.sync_all(
                "incremental", scheduled=True, on_progress=progress
            ),
        )

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running or not self.enabled or self.interval_seconds <= 0:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="pheasant-scheduler",
            daemon=True,
        )
        self._thread.start()
        logger.info("Scheduler started (interval=%ss)", self.interval_seconds)

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=10)
            self._thread = None
            logger.info("Scheduler stopped")

    def _run(self) -> None:
        from pheasant.persistence import workspace_scope
        from pheasant.telemetry.usage import channel

        with channel("indexing"), workspace_scope.system():
            self._beat_forever()

    def _beat_forever(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            try:
                with self._sync_lock:
                    results = self._scheduled_sync()
                    from pheasant.artifacts.maintenance import run_memory_maintenance

                    maintenance = run_memory_maintenance(self.engine)
                    from pheasant.security.idp import run_idp_maintenance

                    idp = run_idp_maintenance(self.engine.config, self.engine.state)
                    from pheasant.security.offboarding import run_account_check

                    run_account_check(self.engine.config, self.engine.state)
            except Exception:
                logger.exception("Scheduled incremental sync failed")
                continue
            if idp and not idp.get("error"):
                logger.debug("IdP group sync refreshed (%s principal(s))", idp["principals"])
            if maintenance and maintenance["report"]["archived"]:
                logger.info(
                    "Memory consolidation archived %s record(s)",
                    maintenance["report"]["archived"],
                )
            logger.debug("Scheduled sync completed for %s source(s)", len(results))
            self._log_upkeep()
            self._request_ledger_upkeep()
            self._gap_upkeep()
            for task in list(self.upkeep):
                try:
                    task()
                except Exception:  # noqa: BLE001 - upkeep must never break the beat
                    logger.warning("Scheduler upkeep failed", exc_info=True)
            self._evaluation_upkeep()


def _iso_seconds_ago(seconds: float) -> str:
    from datetime import UTC, datetime, timedelta

    then = datetime.now(UTC) - timedelta(seconds=float(seconds))
    return then.isoformat(timespec="seconds").replace("+00:00", "Z")
