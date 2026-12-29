from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from pheasant.security import workers

logger = logging.getLogger(__name__)
RESEARCHER = workers.declare(
    "gtm-research", "Researches companies on schedule", ("knowledge.use", "sources.manage")
).name

MODE_ENV = "PHEASANT_GTM_RESEARCH"
LEASE = "__gtm_research__"
POLL_SECONDS = 5.0
SETTLE_SECONDS = 3.0
YIELD_SECONDS = 15 * 60
BUSY_RECHECK_SECONDS = 10.0
RECOVERY_SECONDS = 60.0
QUIET_SECONDS = 60.0


def enabled() -> bool:
    return (os.environ.get(MODE_ENV) or "").strip().lower() == "service"


def handles(mode: str | None) -> bool:
    return enabled() and (mode or "incremental") in {"incremental", "full", "repair"}


def catalog_sources(state: Any) -> list[Any]:
    from pheasant.config.schema import PheasantConfig
    from pheasant_gtm.plugin import SOURCE_TYPE, gtm_settings

    found = []
    for row in state.rows(
        "SELECT name,config_json,enabled FROM sources WHERE type=? AND NOT EXISTS "
        "(SELECT 1 FROM removed_sources r WHERE r.source_id=sources.id) ORDER BY name",
        (SOURCE_TYPE,),
    ):
        if not row["enabled"] or not row["config_json"]:
            continue
        payload = json.loads(row["config_json"])
        if not gtm_settings(payload).get("catalog"):
            continue
        payload["enabled"] = True
        found.append(PheasantConfig.model_validate({"sources": [payload]}).sources[0])
    return found


def _sync_task_id(config: Any, name: str) -> str:
    import hashlib

    digest = hashlib.sha256(f"{config.knowledge_base_id}\0{name}\0incremental".encode())
    return f"idx-{digest.hexdigest()[:24]}"


def _open_states(state: Any, name: str, task_id: str) -> set[str]:
    from pheasant.sync import request_ledger

    try:
        rows = request_ledger.open_requests(state, name, limit=200)
    except Exception:  # noqa: BLE001 - publishing again is the safe answer
        return set()
    return {
        row["state"] for row in rows if row["task_id"] == task_id and not row["cancel_requested_at"]
    }


def _sync_running(engine: Any, name: str) -> bool:
    from pheasant.sync import request_ledger

    task_id = _sync_task_id(engine.config, name)
    return request_ledger.CLAIMED in _open_states(engine.state, name, task_id)


def _others_waiting(engine: Any) -> bool:
    from pheasant.sync.pipeline import content_busy
    from pheasant.sync.queue import queue_from_config

    try:
        catalogs = {source.name for source in catalog_sources(engine.state)}
        queue = queue_from_config(engine.config, engine.state)
    except Exception:  # noqa: BLE001 - unknown is idle, never a catalog held forever
        return False
    try:
        return content_busy(engine.state, queue, catalogs)
    finally:
        if queue is not None:
            queue.close()


def _publish_sync(engine: Any, name: str) -> None:
    from pheasant.sync import request_ledger
    from pheasant.sync.queue import IndexTask, queue_from_config

    config = engine.config
    queue = queue_from_config(config, engine.state)
    if queue is None:
        engine.sync_source(name)
        return
    try:
        task_id = _sync_task_id(config, name)
        if request_ledger.QUEUED in _open_states(engine.state, name, task_id):
            return
        queue.publish(
            IndexTask(
                id=task_id,
                source_id=name,
                mode="incremental",
                payload={"max_depth": None, "full_scan": False, "priority": "bulk"},
                max_attempts=max(1, int(config.sync.queue.max_attempts or 1)),
            )
        )
    finally:
        queue.close()


class ResearchService:
    def __init__(self, engine: Any, *, workers: int | None = None) -> None:
        from pheasant_gtm.connector import catalog_workers

        self.engine = engine
        self.state = engine.state
        self.workers = workers or catalog_workers()
        self.owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self._lease: Any = None
        self._pool: ThreadPoolExecutor | None = None
        self._running: dict[tuple[str, str], Future] = {}
        self._ready: dict[str, float] = {}
        self._holding: dict[str, float] = {}
        self._busy: tuple[float, bool] | None = None
        self._running_seen: dict[str, tuple[float, bool]] = {}
        self._recover_at = 0.0
        self._quiet: dict[str, tuple[tuple, float]] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> ResearchService:
        self._pool = ThreadPoolExecutor(self.workers, thread_name_prefix="gtm-research")
        self._thread = threading.Thread(
            target=workers.running_as(RESEARCHER, self._loop), name="gtm-research", daemon=True
        )
        self._thread.start()
        logger.info("GTM research service started with %d workers", self.workers)
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=30)
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
        if self._lease is not None:
            self._lease.release()
            self._lease = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                busy = self.step()
            except Exception:  # noqa: BLE001 - a failed round is retried, never fatal
                logger.warning("GTM research round failed", exc_info=True)
                busy = False
            self._stop.wait(1.0 if busy else POLL_SECONDS)

    def _held(self) -> bool:
        from pheasant.sync.locks import SourceLease

        if self._lease is not None and self._lease.held:
            return True
        lease = SourceLease(self.state, LEASE, owner=self.owner)
        if lease.try_acquire():
            lease._start_heartbeat()
            self._lease = lease
            return True
        return False

    def step(self) -> bool:
        if not self._held():
            return False
        self._flush()
        from pheasant_gtm import catalog_store as gtm_catalog
        from pheasant_gtm.connector import report_version

        with self._lock:
            self._running = {key: f for key, f in self._running.items() if not f.done()}
            free = self.workers - len(self._running)
        from pheasant.sync.pipeline import runs_automatically

        sources = catalog_sources(self.state)
        now = time.monotonic()
        if now >= self._recover_at:
            for source in sources:
                if gtm_catalog.unindexed_publication(self.state, source.name):
                    with self._lock:
                        self._ready.setdefault(source.name, now)
            self._recover_at = now + RECOVERY_SECONDS

        for source in sources:
            if free <= 0:
                break
            name = source.name
            scheduled = runs_automatically(source)
            with self._lock:
                running = tuple(sorted(key for key in self._running if key[0] == name))
            seen = (gtm_catalog.standing(self.state, name), running, scheduled)
            quiet, until = self._quiet.get(name, ((), 0.0))
            if seen == quiet and now < until:
                continue
            before = free
            for row in gtm_catalog.due(self.state, name, time.time()):
                if free <= 0:
                    break
                if row["requested_at"] is None and row["checked_at"] is not None and not scheduled:
                    continue
                if self._submit(source, row, "research"):
                    free -= 1
            outdated = [
                row
                for row in gtm_catalog.describe_pending(self.state, name)
                if gtm_catalog.indexed(self.state, name, row["company_id"])
            ]
            outdated += gtm_catalog.outdated_reports(self.state, name, report_version())
            for row in {row["company_id"]: row for row in outdated}.values():
                if free <= 0:
                    break
                if self._submit(source, row, "republish"):
                    free -= 1
            if free == before:
                self._quiet[name] = (seen, now + QUIET_SECONDS)
        with self._lock:
            return bool(self._running or self._ready)

    def _submit(self, source: Any, row: dict, work: str) -> bool:
        key = (source.name, row["company_id"])
        with self._lock:
            if key in self._running or self._pool is None:
                return False
            self._running[key] = self._pool.submit(self._run, source, row, work)
        return True

    def _connector(self, source: Any) -> Any:
        from pheasant.sync.connectors import connector_for_source

        connector = connector_for_source(source, self.state)
        connector.sync_mode = "incremental"
        connector.media_store = getattr(self.engine, "media_store", None)
        connector.region_config = self.engine.config
        connector.region_searcher = self.engine.region_searcher
        connector.following_up = False
        connector.listing_progress = None
        connector.activity_runner = "research service"
        return connector

    def _run(self, source: Any, row: dict, work: str) -> None:
        from pheasant.telemetry.usage import channel

        name, company = source.name, row["company_id"]
        try:
            with channel("gtm"), workers.act_as(RESEARCHER):
                connector = self._connector(source)
                if work == "research":
                    error = connector._research_company(row, 1, 1)
                    if error:
                        logger.warning("GTM %s/%s: %s", name, company, error)
                else:
                    connector.republish(row)
        except Exception:  # noqa: BLE001 - one company never stops the others
            logger.warning("GTM research of %s/%s failed", name, company, exc_info=True)
        with self._lock:
            self._ready.setdefault(name, time.monotonic())

    def _own_sync_running(self, name: str, now: float) -> bool:
        seen = self._running_seen.get(name)
        if seen is None or now - seen[0] >= BUSY_RECHECK_SECONDS:
            try:
                seen = (now, _sync_running(self.engine, name))
            except Exception:  # noqa: BLE001 - unknown is not running
                seen = (now, False)
            self._running_seen[name] = seen
        return seen[1]

    def _others_busy(self, now: float) -> bool:
        if self._busy is None or now - self._busy[0] >= BUSY_RECHECK_SECONDS:
            self._busy = (now, _others_waiting(self.engine))
        return self._busy[1]

    def _flush(self) -> None:
        now = time.monotonic()
        with self._lock:
            due = [name for name, at in self._ready.items() if now - at >= SETTLE_SECONDS]
        if not due:
            return
        for name in due:
            held = self._holding.setdefault(name, now)
            if now - held < YIELD_SECONDS and (
                self._own_sync_running(name, now) or self._others_busy(now)
            ):
                continue
            with self._lock:
                self._ready.pop(name, None)
            self._holding.pop(name, None)
            self._running_seen.pop(name, None)
            try:
                _publish_sync(self.engine, name)
            except Exception:  # noqa: BLE001 - the beat's sync still indexes it
                logger.warning("GTM could not ask for a sync of %s", name, exc_info=True)


def background(context: Any) -> ResearchService | None:
    if not enabled() or not getattr(context, "indexes_locally", False):
        return None
    return ResearchService(context.engine)
