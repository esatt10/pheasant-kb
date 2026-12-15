"""Catalog research beside the writer, not inside it.

A catalog sync used to research its companies inside the sync: crawl each
site, extract, judge NAICS and write descriptions with models, then index.
The indexer is the region's one writer and runs one sync at a time, so a
seventeen-company refresh held it for sixteen minutes and every other source's
sync waited behind it as "awaiting an indexer" (prod, 2026-12-09), though the
research itself commits nothing.

With ``PHEASANT_GTM_RESEARCH=service`` the indexer's own process researches
instead, in a pool of ``catalog_workers()`` threads outside the writer, and
asks for a short catalog sync as each company is ready. That sync only indexes
what is ready (`connector._catalog_items`), and syncs requested while one
waits fold into it (`sync/request_ledger.fold`). Descriptions are answered
from a company's indexed pages, so a company whose new publication is not
indexed yet waits for the sync that indexes it and is described afterwards,
again outside the writer. One process per knowledge base researches (a lease),
so a standby indexer never collects the company the leader is collecting.

A ``full`` or ``repair`` sync asks for every company to be researched again
and re-indexes what is published, so it too returns the writer at once.

The syncs the service asks for give way to other sources' syncs
(`_others_waiting`): while another source is syncing or waiting to, a catalog
sync is held, up to YIELD_SECONDS, so a person's sync of their own documents
never waits behind a catalog's (prod, 2026-12-09: eleven catalog syncs asked
for back to back while research ran). Nor is a catalog's next sync queued
while its last one still runs (`_sync_running`): queued then, it would be
claimed ahead of any source's sync published after it (prod pre.10: a web
collection waited behind two catalog syncs).

Off by default: standalone and every existing test research inside the sync
exactly as before.
"""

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

logger = logging.getLogger(__name__)

#: ``service`` turns it on, on every tier that serves GTM (the api, so a
#: refresh does not publish a sync, and the indexer, which researches).
MODE_ENV = "PHEASANT_GTM_RESEARCH"
LEASE = "__gtm_research__"
#: How often an idle service looks for work, and how long it lets completions
#: gather before asking for the sync that indexes them.
POLL_SECONDS = 5.0
SETTLE_SECONDS = 3.0
#: The longest a ready catalog waits for other sources' syncs before it asks
#: for its own anyway, which then waits its turn like any other.
YIELD_SECONDS = 15 * 60
#: How long one reading of "are other sources syncing?" stands while held.
BUSY_RECHECK_SECONDS = 10.0
RECOVERY_SECONDS = 60.0


def enabled() -> bool:
    return (os.environ.get(MODE_ENV) or "").strip().lower() == "service"


def handles(mode: str | None) -> bool:
    """Whether a catalog sync in ``mode`` leaves research to the service:
    every mode (a ``full`` or ``repair`` sync asks it to research everyone)."""

    return enabled() and (mode or "incremental") in {"incremental", "full", "repair"}


def catalog_sources(state: Any) -> list[Any]:
    """Every enabled GTM catalog source registered in this knowledge base."""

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
        # As `SourceRegistry.adopt` reads a registered source.
        found.append(PheasantConfig.model_validate({"sources": [payload]}).sources[0])
    return found


def _sync_task_id(config: Any, name: str) -> str:
    """The id the scheduler's beat gives an incremental sync of ``name``, so they fold."""

    import hashlib

    digest = hashlib.sha256(f"{config.knowledge_base_id}\0{name}\0incremental".encode())
    return f"idx-{digest.hexdigest()[:24]}"


def _open_states(state: Any, name: str, task_id: str) -> set[str]:
    """The states (queued, claimed) of this catalog's open sync requests.

    A queued one lists the catalog when an indexer claims it, so it will carry
    what is ready now; another would only fold into it. A claimed one is
    running: its listing may have been read before this research finished, so
    the next sync is held until it ends rather than queued behind it, where it
    would be claimed before any other source's sync published meanwhile.
    Unknown reads as none, which publishes.
    """

    from pheasant.sync import request_ledger

    try:
        rows = request_ledger.open_requests(state, name, limit=200)
    except Exception:  # noqa: BLE001 - publishing again is the safe answer
        return set()
    return {
        row["state"] for row in rows if row["task_id"] == task_id and not row["cancel_requested_at"]
    }


def _sync_running(engine: Any, name: str) -> bool:
    """Whether a sync of catalog ``name`` is claimed by an indexer now."""

    from pheasant.sync import request_ledger

    task_id = _sync_task_id(engine.config, name)
    return request_ledger.CLAIMED in _open_states(engine.state, name, task_id)


def _others_waiting(engine: Any) -> bool:
    """Whether a source other than a GTM catalog is syncing or queued to.

    Read as the scheduler's ``yield_to_content`` reads it
    (`pipeline.content_busy`), with every catalog excluded so two catalogs
    never wait on each other. Unknown reads as idle.
    """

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
    """Ask the writer to index ``name``: a queued task, or a sync here."""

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
                # A catalog refresh is background work: with lanes
                # (`sync/lanes.py`) a person's edit is always run first.
                payload={"max_depth": None, "full_scan": False, "priority": "bulk"},
                max_attempts=max(1, int(config.sync.queue.max_attempts or 1)),
            )
        )
    finally:
        queue.close()


class ResearchService:
    """The pool, its lease and the loop that feeds it."""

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
        #: When each source first had a sync to ask for that it held back.
        self._holding: dict[str, float] = {}
        self._busy: tuple[float, bool] | None = None
        self._running_seen: dict[str, tuple[float, bool]] = {}
        self._recover_at = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ lifecycle

    def start(self) -> ResearchService:
        self._pool = ThreadPoolExecutor(self.workers, thread_name_prefix="gtm-research")
        self._thread = threading.Thread(target=self._loop, name="gtm-research", daemon=True)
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

    # ---------------------------------------------------------------- rounds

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
        """One round: hand new work to the pool, ask for syncs that are due.

        True while anything is running or waiting to be indexed.
        """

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
            for row in gtm_catalog.due(self.state, name, time.time()):
                if free <= 0:
                    break
                # Asked for, or never researched, runs whatever the schedule;
                # only a scheduled re-check waits for the pipeline to allow it.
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
            with channel("gtm"):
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
        """Ask for one sync per source once its completions have settled,
        unless its own sync is still running or other sources' syncs are
        running or waiting (each held at most YIELD_SECONDS)."""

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
    """The extension's background hook: a service on a process that writes."""

    if not enabled() or not getattr(context, "indexes_locally", False):
        return None
    return ResearchService(context.engine)
