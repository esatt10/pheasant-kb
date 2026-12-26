from __future__ import annotations

import logging
import os
import socket
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant import cancel_scope
from pheasant.persistence.heartbeat import Heartbeat, HeartbeatWriter
from pheasant.sync import request_ledger as requests
from pheasant.sync.locks import SOURCE_HEARTBEAT_SECONDS, SOURCE_STALE_SECONDS

logger = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 1.0

WATCH_INTERVAL_SECONDS = 1.0

EXPIRED_HEARTBEAT = "1970-01-01T00:00:00+00:00"

SUPERVISOR_ENV = "PHEASANT_SYNC_SUPERVISOR"


class SyncCancelled(cancel_scope.Stopped): ...


_REQUEST: ContextVar[str | None] = ContextVar("pheasant_sync_request", default=None)


def current_request() -> str | None:
    return _REQUEST.get()


class bound_request:  # noqa: N801 - a context manager, named like contextlib's
    def __init__(self, request_id: str | None) -> None:
        self.request_id = request_id
        self._token: Any = None

    def __enter__(self) -> str | None:
        self._token = _REQUEST.set(self.request_id)
        return self.request_id

    def __exit__(self, *_exc: Any) -> None:
        _REQUEST.reset(self._token)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _stale_before(stale_after_s: float = SOURCE_STALE_SECONDS) -> str:
    return (datetime.now(UTC) - timedelta(seconds=stale_after_s)).isoformat()


class SyncRun:
    def __init__(
        self,
        state: Any,
        source_id: str,
        *,
        heartbeat_interval_s: float = SOURCE_HEARTBEAT_SECONDS,
        check_interval_s: float | None = None,
        watch_interval_s: float | None = None,
        request_id: str | None = None,
        owner: str | None = None,
    ) -> None:
        self.state = state
        self.source_id = source_id
        self.request_id = request_id if request_id is not None else current_request()
        self.watch_interval_s = (
            WATCH_INTERVAL_SECONDS if watch_interval_s is None else watch_interval_s
        )
        self.signal = cancel_scope.StopSignal()
        self._scope: Any = None
        self._next_beat = 0.0
        supervisor = os.environ.get(SUPERVISOR_ENV)
        self.run_id = f"{supervisor}.{uuid.uuid4().hex}" if supervisor else uuid.uuid4().hex
        self.owner = owner or f"{socket.gethostname()}:{os.getpid()}"
        self.heartbeat_interval_s = heartbeat_interval_s
        self.check_interval_s = (
            CHECK_INTERVAL_SECONDS if check_interval_s is None else check_interval_s
        )
        self._registered = False
        self.predecessor_died = False
        self._next_check = 0.0
        self._heartbeat: Heartbeat | None = None

    def __enter__(self) -> SyncRun:
        now = _now()
        try:
            self.predecessor_died = bool(
                self.state.rows("SELECT 1 FROM sync_runs WHERE source_id=?", (self.source_id,))
            )
            self.state.execute(
                "INSERT INTO sync_runs(source_id, run_id, owner, started_at, heartbeat_at, "
                "cancel_requested_at, cancel_requested_by, cancel_reason) "
                "VALUES(?,?,?,?,?,NULL,NULL,NULL) ON CONFLICT(source_id) DO UPDATE SET "
                "run_id=excluded.run_id, owner=excluded.owner, "
                "started_at=excluded.started_at, heartbeat_at=excluded.heartbeat_at, "
                "cancel_requested_at=NULL, cancel_requested_by=NULL, cancel_reason=NULL",
                (self.source_id, self.run_id, self.owner, now, now),
            )
            self._registered = True
        except Exception:  # noqa: BLE001 - see the class docstring
            logger.warning("could not register the sync of %s as running", self.source_id)
            logger.debug("sync_runs registration failed", exc_info=True)
            return self
        self._scope = cancel_scope.bound(self.signal)
        self._scope.__enter__()
        self._next_beat = time.monotonic() + self.heartbeat_interval_s
        self._heartbeat = Heartbeat(
            self.state,
            f"sync-run-{self.source_id}",
            self._beat,
            max(0.05, min(self.watch_interval_s, self.heartbeat_interval_s)),
        ).start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self._scope is not None:
            self._scope.__exit__(None, None, None)
            self._scope = None
        if self._heartbeat is not None:
            self._heartbeat.stop()
            self._heartbeat = None
        if not self._registered:
            return
        try:
            self.state.execute(
                "DELETE FROM sync_runs WHERE source_id=? AND run_id=?",
                (self.source_id, self.run_id),
            )
        except Exception:  # noqa: BLE001 - shutdown must not raise
            logger.debug("could not clear the sync_runs row for %s", self.source_id, exc_info=True)

    _CANCEL_COLUMNS = "cancel_requested_at, cancel_requested_by, cancel_reason"

    def _beat(self, writer: HeartbeatWriter) -> None:
        now = time.monotonic()
        if now >= self._next_beat:
            self._next_beat = now + self.heartbeat_interval_s
            rows = writer.execute(
                "UPDATE sync_runs SET heartbeat_at=? WHERE source_id=? AND run_id=? "
                f"RETURNING {self._CANCEL_COLUMNS}",
                (_now(), self.source_id, self.run_id),
            )
        elif self.signal.is_set():
            return
        else:
            rows = writer.execute(
                f"SELECT {self._CANCEL_COLUMNS} FROM sync_runs WHERE source_id=? AND run_id=?",
                (self.source_id, self.run_id),
            )
        if self._observe(rows) or self.signal.is_set() or not self.request_id:
            return
        self._observe(
            writer.execute(
                f"SELECT {self._CANCEL_COLUMNS} FROM sync_requests "
                "WHERE id=? AND cancel_requested_at IS NOT NULL",
                (self.request_id,),
            )
        )

    def _observe(self, rows: list[Any]) -> bool:
        if rows and rows[0]["cancel_requested_at"]:
            self.signal.set(
                str(rows[0]["cancel_requested_by"] or ""), str(rows[0]["cancel_reason"] or "")
            )
            return True
        return False

    def _cancelled(self) -> SyncCancelled:
        return SyncCancelled(self.signal.requested_by, self.signal.reason)

    def poll(self, *, force: bool = False) -> SyncCancelled | None:
        if not self._registered:
            return None
        if self.signal.is_set():
            return self._cancelled()
        now = time.monotonic()
        if not force and now < self._next_check:
            return None
        self._next_check = now + self.check_interval_s
        try:
            rows = self.state.rows(
                f"SELECT {self._CANCEL_COLUMNS} FROM sync_runs WHERE source_id=? AND run_id=?",
                (self.source_id, self.run_id),
            )
            if not self._observe(rows) and self.request_id:
                ledger = requests.cancel_of(self.state, self.request_id)
                self._observe([ledger] if ledger else [])
        except Exception:  # noqa: BLE001 - a failed check must not stop work
            logger.debug("sync_runs cancel check failed for %s", self.source_id, exc_info=True)
            return None
        return self._cancelled() if self.signal.is_set() else None

    def checkpoint(self) -> None:
        cancelled = self.poll()
        if cancelled is not None:
            raise cancelled


def request_cancel(
    state: Any,
    source_id: str,
    *,
    requested_by: str,
    reason: str = "",
    stale_after_s: float = SOURCE_STALE_SECONDS,
) -> dict[str, Any] | None:
    now = _now()
    rows = state.execute_returning(
        "UPDATE sync_runs SET "
        "cancel_requested_by=CASE WHEN cancel_requested_at IS NULL THEN ? "
        "ELSE cancel_requested_by END, "
        "cancel_reason=CASE WHEN cancel_requested_at IS NULL THEN ? ELSE cancel_reason END, "
        "cancel_requested_at=COALESCE(cancel_requested_at, ?) "
        "WHERE source_id=? AND heartbeat_at >= ? "
        "RETURNING run_id, owner, started_at, cancel_requested_at, cancel_requested_by, "
        "cancel_reason",
        (requested_by, reason or None, now, source_id, _stale_before(stale_after_s)),
    )
    if not rows:
        return None
    accepted = dict(rows[0])
    accepted["first_request"] = accepted.get("cancel_requested_at") == now
    return accepted


def running(
    state: Any, source_id: str, *, stale_after_s: float = SOURCE_STALE_SECONDS
) -> dict[str, Any] | None:
    rows = state.rows(
        "SELECT run_id, owner, started_at, heartbeat_at, cancel_requested_at, "
        "cancel_requested_by FROM sync_runs WHERE source_id=? AND heartbeat_at >= ?",
        (source_id, _stale_before(stale_after_s)),
    )
    return dict(rows[0]) if rows else None


def running_by_source(
    state: Any, source_ids: list[str], *, stale_after_s: float = SOURCE_STALE_SECONDS
) -> dict[str, dict[str, Any]]:
    if not source_ids:
        return {}
    clause, params = state.dialect.in_clause("source_id", source_ids)
    rows = state.rows(
        "SELECT source_id, run_id, owner, started_at, heartbeat_at, cancel_requested_at, "
        f"cancel_requested_by FROM sync_runs WHERE {clause} AND heartbeat_at >= ?",
        (*params, _stale_before(stale_after_s)),
    )
    return {str(row["source_id"]): dict(row) for row in rows}


def cancel_source(
    state: Any,
    source_id: str,
    *,
    requested_by: str,
    reason: str = "",
) -> dict[str, Any] | None:
    run = request_cancel(state, source_id, requested_by=requested_by, reason=reason)
    stamp = str((run or {}).get("cancel_requested_at") or _now())
    try:
        reached = requests.request_cancel(
            state, source_id, requested_by=requested_by, reason=reason, now=stamp
        )
    except Exception:  # noqa: BLE001 - see the docstring
        logger.warning("could not record the cancel of %s's queued syncs", source_id, exc_info=True)
        reached = []
    if run is None and not reached:
        return None
    first = bool(run and run.get("first_request")) or any(
        row.get("cancel_requested_at") == stamp for row in reached
    )
    return {"run": run, "requests": reached, "first_request": first}


def record_cancelled_before_reading(
    state: Any,
    source_id: str,
    cancelled: cancel_scope.Stopped,
    *,
    mode: str,
    stage: str,
    started_at: str | None = None,
) -> dict[str, Any]:
    now = _now()
    outcome = {
        "requested_by": cancelled.requested_by,
        "reason": cancelled.reason or None,
        "stage": stage,
        "processed_items": 0,
    }
    try:
        state.append_sync_event(
            state.new_sync_event_id(),
            source_id,
            "sync.cancelled",
            "cancelled",
            started_at or now,
            now,
            {"mode": mode, "cancelled": outcome},
        )
    except Exception:  # noqa: BLE001 - the stop itself already happened
        logger.warning("could not record the cancel of %s", source_id, exc_info=True)
    return outcome


def admit_index_task(engine: Any, task: Any) -> Any:
    from pheasant.sync.engine import SyncResult

    admission = requests.admit(engine.state, task, f"{socket.gethostname()}:{os.getpid()}")
    if admission.runs:
        return None
    source_id = str(task.source_id)
    if admission.verdict == "finished":
        logger.info("%s: sync request already finished; not running it again", source_id)
        nodes, edges = engine._graph_counts()
        return SyncResult(source_id, 0, 0, nodes, edges, "skipped", {"reason": "already finished"})
    cancelled = SyncCancelled(admission.requested_by or "", admission.reason or "")
    logger.info("%s: sync %s before it started", source_id, cancelled)
    return cancelled_before_reading(engine, source_id, cancelled, str(task.mode), "queued")


def cancelled_before_reading(
    engine: Any, source_name: str, cancelled: Any, mode: str, stage: str
) -> Any:
    from pheasant.sync.engine import SyncResult

    outcome = record_cancelled_before_reading(
        engine.state, source_name, cancelled, mode=str(mode), stage=stage
    )
    nodes, edges = engine._graph_counts()
    return SyncResult(source_name, 0, 0, nodes, edges, "cancelled", {"cancelled": outcome})


def cancellable(
    prepared_items: Any,
    run: SyncRun,
    processed: set[str],
    stopped: list[SyncCancelled],
):
    iterator = iter(prepared_items)
    try:
        while True:
            try:
                prepared = next(iterator)
            except StopIteration:
                return
            except Exception:
                if (cancelled := run.poll(force=True)) is not None:
                    stopped.append(cancelled)
                    return
                raise
            if (cancelled := run.poll()) is not None:
                stopped.append(cancelled)
                return
            yield prepared
            processed.add(prepared.item.identity)
    finally:
        close = getattr(prepared_items, "close", None)
        if close is not None:
            close()


def finish_cancelled(
    engine: Any,
    cancelled: SyncCancelled,
    *,
    source: Any,
    connector: Any,
    mode: str,
    manifest: dict[str, Any],
    items: list[Any],
    processed: set[str],
    counts: dict[str, int],
    started_at: str,
    report: Callable[..., None],
    embedding_progress: Callable[[int], None],
    details: dict[str, Any],
) -> Any:
    from pheasant.ingestion.pipeline import utc_now
    from pheasant.sync.engine import SyncResult

    indexed = int(counts.get("indexed") or 0)
    skipped = int(counts.get("skipped") or 0)
    total_items = len(items)
    logger.info(
        "Sync of %s %s after %d of %d item(s)",
        source.name,
        cancelled,
        len(processed),
        total_items,
    )
    report("cancelling", len(processed), total_items, str(cancelled))
    if engine.vectors is not None:
        engine.vectors.flush(on_progress=embedding_progress, source_id=source.name)
    with engine._sync_mutex:
        if indexed:
            engine.flush_node_index()
            engine.graph_store.save(engine.config.knowledge_base_id, engine.graph_builder.graph)
            engine._graph_dirty = False
            engine._last_checkpoint = time.monotonic()
            engine.state.set_fingerprint(
                engine._ENRICH_DIRTY_SCOPE.format(name=source.name), "1", utc_now()
            )
        engine.manifests.save(source.name, manifest)
        engine.reconcile_node_index(source.name)
    partial = connector.partial_checkpoint_from_items(items, processed)
    if partial is not None:
        cursor, high_watermark = partial
        high_watermark.update(
            {"indexed_artifacts": indexed, "skipped_artifacts": skipped, "cancelled": True}
        )
        connector.set_checkpoint(cursor, high_watermark, "cancelled")
    engine.state.mark_source_status(source.name, "cancelled")
    outcome = {
        "requested_by": cancelled.requested_by,
        "reason": cancelled.reason or None,
        "processed_items": len(processed),
        "total_items": total_items,
        "checkpoint_saved": partial is not None,
    }
    now = utc_now()
    engine.state.append_sync_event(
        engine.state.new_sync_event_id(),
        source.name,
        "sync.cancelled",
        "cancelled",
        started_at,
        now,
        {
            "mode": mode,
            "connector_type": connector.connector_type,
            "fetched": int(counts.get("fetched") or 0),
            "skipped": int(counts.get("transfer_skipped") or 0),
            "indexed_artifacts": indexed,
            "skipped_artifacts": skipped,
            "cancelled": outcome,
            **details,
        },
    )
    graph_nodes, graph_edges = engine._graph_counts()
    return SyncResult(
        source.name,
        indexed,
        skipped,
        graph_nodes,
        graph_edges,
        "cancelled",
        {
            "connector_type": connector.connector_type,
            "fetched": int(counts.get("fetched") or 0),
            "skipped": int(counts.get("transfer_skipped") or 0),
            "cancelled": outcome,
            **details,
        },
    )


def skip_disabled(engine: Any, source_id: str) -> Any:
    registered = engine.state.get_source(source_id)
    if registered is None or int(registered["enabled"] or 0):
        return None
    from pheasant.sync.engine import SyncResult

    logger.info("Skipping queued sync of %s: the source is disabled", source_id)
    nodes, edges = engine._graph_counts()
    return SyncResult(source_id, 0, 0, nodes, edges, "disabled", {"skipped": "source disabled"})
