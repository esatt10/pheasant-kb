from __future__ import annotations

import inspect
import json
import logging
import os
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from pheasant import cancel_scope
from pheasant.capacity import GRAPH_SHARE_OF_RSS, RSS_BYTES_PER_NODE
from pheasant.capacity import project as project_capacity
from pheasant.config.schema import FILESYSTEM_SOURCE_TYPES, PheasantConfig, SourceConfig
from pheasant.graph.builder import GraphBuilder
from pheasant.graph.simple import writing_source as writing
from pheasant.ingestion.captioner import captioner_from_config, source_includes_images
from pheasant.ingestion.content_types import DOCUMENT_EXTENSIONS
from pheasant.ingestion.extractor import extractor_from_config, source_includes_documents
from pheasant.ingestion.media import media_store_for_config, stored_suffix
from pheasant.ingestion.pipeline import (
    git_state,
    parse_connector_payload,
    sha256_bytes,
    utc_now,
)
from pheasant.ingestion.transcriber import source_includes_audio, transcriber_from_config
from pheasant.ingestion.walk import (
    SyncBudgetExceeded,
    WalkBudget,
    aggregate_depth_counts,
    walk_source,
)
from pheasant.persistence import commit_fence, pack_tables, workspace_scope
from pheasant.persistence.graph_store import GraphStore
from pheasant.persistence.manifest import ManifestStore
from pheasant.persistence.paths import StatePaths
from pheasant.persistence.state_store import StateStore
from pheasant.registry.source_registry import SourceRegistry
from pheasant.search import embedding_selection, embedding_spaces, pack_index
from pheasant.search.node_index import NodeIndex
from pheasant.search.vector_store import (
    VectorSearcher,
    vector_indexer_from_config,
)
from pheasant.security import corpus_policy
from pheasant.sync import (
    archived,
    attached,
    commit_mutex,
    enrich_passes,
    failures,
    file_order,
    follow_up,
    graph_flush,
    history_pass,
    lanes,
    limits,
    meaning,
    pack_switch,
    permissions,
    post_sync,
    reconcile,
    unchanged,
    upkeep,
)
from pheasant.sync import doc_timing as timings
from pheasant.sync import health as read_health
from pheasant.sync import request_ledger as sync_requests
from pheasant.sync.cancellation import (
    SyncCancelled,
    admit_index_task,
    bound_request,
    cancellable,
    cancelled_before_reading,
    finish_cancelled,
    skip_disabled,
)
from pheasant.sync.checkpoint_interval import (
    optimal_checkpoint_interval as optimal_checkpoint_interval,
)
from pheasant.sync.connectors import (
    ConnectorItem,
    ConnectorUnavailable,
    ItemNotModified,
    connector_for_source,
)
from pheasant.sync.content_guard_pass import GuardPass
from pheasant.sync.fingerprint import (
    EMBEDDING_SCOPE,
    SOURCE_SCOPE,
    embedding_change,
    embedding_fingerprint,
    needs_rebuild,
    source_fingerprint,
)
from pheasant.sync.graph_events import notifier_from_config as graph_notifier_from_config
from pheasant.sync.graph_history import snapshot_after_sync
from pheasant.sync.locks import SourceLease, source_lock
from pheasant.sync.pacing import serve_yield
from pheasant.sync.page_batches import PAGES, Page, PageBatches, settled
from pheasant.sync.pdf_split import attach_fleet_pages, reads_locally
from pheasant.sync.pipeline import beat_sources, default_interval, startup_sources
from pheasant.sync.preparation import (  # noqa: F401 - re-exported for callers and tests
    ReadFailures,
    _media_bytes,
    _prepare_filesystem_item_process,
    _PreparedItem,
    _process_cpu_capacity,
    _process_safe_text_path,
    _remote_inflight_batches,
)
from pheasant.sync.publication_time import _published_timestamp
from pheasant.sync.queue import queue_from_config
from pheasant.sync.saturation import CommitAuthorityMeter
from pheasant.sync.vanished import prune_vanished
from pheasant.telemetry.sync_trace import current as _current_sync_trace
from pheasant.telemetry.usage import METER as usage_meter
from pheasant.upkeep import pressure

logger = logging.getLogger(__name__)


SyncMode = Literal["incremental", "full", "validate_only", "repair"]
SYNC_MODES = {"incremental", "full", "validate_only", "repair"}
FULL_RESUME_SCOPE = commit_fence.FULL_RESUME_SCOPE

ProgressHook = Callable[..., None]


def _http_status(exc: BaseException) -> int | None:
    code = getattr(exc, "code", None)
    return code if isinstance(code, int) and not isinstance(code, bool) else None


def _hook_accepts_meta(hook: ProgressHook) -> bool:
    try:
        signature = inspect.signature(hook)
    except (TypeError, ValueError):
        return False
    positional = 0
    for parameter in signature.parameters.values():
        if parameter.kind is inspect.Parameter.VAR_POSITIONAL:
            return True
        if parameter.kind is inspect.Parameter.VAR_KEYWORD:
            continue
        if parameter.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            positional += 1
    return positional >= 5


def _progress_reporter(hook: ProgressHook | None, source_name: str):
    if hook is None:
        return lambda *_args, **_kwargs: None

    wants_meta = _hook_accepts_meta(hook)

    def report(
        phase: str,
        current: int = 0,
        total: int | None = None,
        detail: str = "",
        **stats: Any,
    ) -> None:
        try:
            if wants_meta:
                hook(phase, current, total, detail, {"source": source_name, **stats})
            else:
                hook(phase, current, total, detail)
        except Exception:  # pragma: no cover - progress is never load-bearing
            logger.debug("progress hook failed for %s", source_name, exc_info=True)

    return report


@dataclass(frozen=True)
class SyncResult:
    source_id: str
    indexed_artifacts: int
    skipped_artifacts: int
    graph_nodes: int
    graph_edges: int
    status: str = "healthy"
    details: dict = field(default_factory=dict)


class SyncEngine:
    def __init__(
        self,
        config: PheasantConfig,
        paths: StatePaths | None = None,
        state: StateStore | None = None,
        *,
        load_persisted_graph: bool = True,
        defer_persisted_graph_load: bool = False,
        initialize_indexing_components: bool = True,
    ):
        self.config = config
        self.paths = paths or StatePaths.from_config(config)
        self.paths.ensure()
        self.state = state or StateStore.from_config(self.config)
        usage_meter.bind_for(config, self.state)
        self.state.migrate()
        from pheasant import connections

        connections.install(self.config, self.state)
        self._sync_mutex = commit_mutex.CommitMutex()
        SourceRegistry(self.config, self.state).initialize()
        self.manifests = ManifestStore(self.paths.manifests, self.state)
        self.graph_store = GraphStore(
            self.paths.graphs, state=self.state, graph_format=config.storage.graph_format
        )
        self.graph_store.import_persisted_file(config.knowledge_base_id)
        self._graph_notifier = graph_notifier_from_config(config)
        self.commit_meter = CommitAuthorityMeter()
        self.graph_store.on_publish = self._on_graph_published
        self.graph_builder = GraphBuilder(config)
        self._loads_persisted_graph = bool(load_persisted_graph)
        self._row_working_set = bool(load_persisted_graph and defer_persisted_graph_load)
        self._graph_loaded = not self._loads_persisted_graph
        self._loaded_graph_generation: str | None = None
        self._generation_ttl = 2.0
        self._generation_at = 0.0
        self.loaded_graph_published_at: float | None = None
        if self._loads_persisted_graph and not defer_persisted_graph_load:
            existing = self.graph_store.load(config.knowledge_base_id)
            if len(existing):
                self.graph_builder.graph = existing
            self._graph_loaded = True
            self._note_loaded_generation()
        pack_index.place(self.state, config.pheasant.exports_path)
        embedding_selection.apply_active(config, self.state)
        self.vectors = (
            vector_indexer_from_config(config, background=True, state=self.state)
            if initialize_indexing_components
            else None
        )
        self.captioner = captioner_from_config(config) if initialize_indexing_components else None
        self.media_store = media_store_for_config(config)
        self._follow_ups: set[str] = set()
        self.space_lock, self.syncing = threading.RLock(), 0
        self.unsettled: set[str] = set()
        self.embeds_later = False
        self.meaning: meaning.Catcher | None = None
        self.transcriber = (
            transcriber_from_config(config) if initialize_indexing_components else None
        )
        self.extractor = extractor_from_config(config) if initialize_indexing_components else None
        self._graph_dirty = False
        self._entities_linked_whole: set[str] = set()
        self._last_checkpoint = time.monotonic()
        self._last_save_seconds = 0.0
        self.node_index = NodeIndex(self.state)

    def close(self) -> None:
        try:
            self.checkpoint_graph()
        except Exception as exc:  # pragma: no cover - shutdown must not raise
            logger.warning("Could not checkpoint graph on shutdown: %s", exc)
        if self.vectors is not None:
            try:
                self.vectors.flush()
                if actor := getattr(self.vectors.store, "maintenance", None):
                    actor.close()
            except Exception as exc:  # pragma: no cover - shutdown must not raise
                logger.warning("Could not flush vector store on shutdown: %s", exc)
        usage_meter.unbind(self.state)
        from pheasant.sync.history_publisher import close as close_history

        close_history(self)
        try:
            self._graph_notifier.close()
        except Exception as exc:  # pragma: no cover - shutdown must not raise
            logger.warning("Could not close the graph event client: %s", exc)
        self.state.close()

    def checkpoint_graph(
        self,
        source_name: str | None = None,
        manifest: dict | None = None,
    ) -> bool:
        if not self._graph_dirty:
            return False
        self.flush_node_index(source_name)
        started = time.monotonic()
        self.graph_store.save(self.config.knowledge_base_id, self.graph_builder.graph, source_name)
        if source_name and manifest is not None:
            kb = self.config.knowledge_base_id
            commit_fence.finish_source(self.state, kb, source_name, manifest, visible=False)
            resume_scope = FULL_RESUME_SCOPE.format(name=source_name)
            if self.state.get_fingerprint(resume_scope) in {"starting", "cleared"}:
                self.state.set_fingerprint(resume_scope, "checkpointed", utc_now())
        self._last_save_seconds = time.monotonic() - started
        self._graph_dirty = self.graph_builder.graph.owes_graph_delta()
        self._last_checkpoint = time.monotonic()
        return True

    def reload_graph(self) -> int:
        if self._row_working_set:
            self._reset_row_working_set()
            return self.graph_store.counts(self.config.knowledge_base_id)[0]
        if not self._loads_persisted_graph:
            self._note_loaded_generation()
            return 0
        loaded = self.graph_store.load(self.config.knowledge_base_id)
        if not len(loaded):
            return 0
        self.graph_builder.graph = loaded
        self._graph_loaded = True
        loaded.take_index_delta()
        self.node_index._populated = False
        self._note_loaded_generation()
        logger.info(
            "Reloaded graph from state: %d nodes (generation %s)",
            loaded.number_of_nodes(),
            self.loaded_graph_generation or "unlabelled",
        )
        return loaded.number_of_nodes()

    @property
    def loaded_graph_generation(self) -> str | None:
        if self._loads_persisted_graph:
            return self._loaded_graph_generation
        now = time.monotonic()
        if now - self._generation_at > self._generation_ttl:
            record = self.graph_store.published_generation(self.config.knowledge_base_id)
            self._loaded_graph_generation = str(record["generation_id"]) if record else None
            self._generation_at = now
        return self._loaded_graph_generation

    @loaded_graph_generation.setter
    def loaded_graph_generation(self, value: str | None) -> None:
        self._loaded_graph_generation = value

    def serving_graph(self) -> Any:
        if self._loads_persisted_graph and not workspace_scope.REGION.enforced:
            return self.graph_builder.graph
        return self.graph_store.serving_graph(self.config.knowledge_base_id)

    def _on_graph_published(self, kb_id: str, record: dict) -> None:
        self._loaded_graph_generation = str(record.get("generation_id") or "") or None
        self.loaded_graph_published_at = _published_timestamp(record.get("published_at"))
        if self._graph_notifier.enabled:
            self._graph_notifier.publish(kb_id, record)

    def _note_loaded_generation(self) -> None:
        try:
            record = self.graph_store.published_generation(self.config.knowledge_base_id)
        except Exception:  # noqa: BLE001 - a label must not break a load
            record = None
        self._loaded_graph_generation = str(record["generation_id"]) if record else None
        self.loaded_graph_published_at = (
            _published_timestamp(record.get("published_at")) if record else None
        )

    def _ensure_persisted_graph_loaded(self) -> None:
        if self._graph_loaded or not self._loads_persisted_graph:
            return
        with self._sync_mutex:
            if self._graph_loaded:
                return
            if self._row_working_set:
                self._reset_row_working_set()
                return
            loaded = self.graph_store.load(self.config.knowledge_base_id)
            if len(loaded):
                self.graph_builder.graph = loaded
                loaded.take_index_delta()
            self._graph_loaded = True
            self._note_loaded_generation()

    def _reset_row_working_set(self) -> None:
        from pheasant.graph.working_set import RowWorkingSet

        self.graph_builder.graph = RowWorkingSet(
            self.graph_store.rows, self.config.knowledge_base_id
        )
        self.graph_builder.upsert_node(
            self.config.knowledge_base_id, "knowledge_base", self.config.knowledge_base_id, {}
        )
        self.graph_builder._detached.clear()
        self._graph_loaded = True
        self._note_loaded_generation()

    def _graph_counts(self) -> tuple[int, int]:
        if self._graph_loaded or not self._loads_persisted_graph:
            graph = self.graph_builder.graph
            return graph.number_of_nodes(), graph.number_of_edges()
        return self.graph_store.counts(self.config.knowledge_base_id)

    def _not_indexed(self, source_name: str, status: str, details: dict) -> SyncResult:
        self.state.mark_source_status(source_name, status)
        return SyncResult(source_name, 0, 0, *self._graph_counts(), status, details)

    _INDEX_REBUILD_THRESHOLD = 20_000

    def flush_node_index(self, source: str | None = None) -> int:
        try:
            upserts, removals = self.graph_builder.graph.take_index_delta(source)
            if not upserts and not removals:
                return 0
            large = len(upserts) + len(removals) > self._INDEX_REBUILD_THRESHOLD
            if large and not self.node_index.populated():
                return self.rebuild_node_index()
            return self.node_index.apply(upserts, removals)
        except Exception as exc:  # pragma: no cover - cache maintenance
            logger.warning("Could not update the graph node index: %s", exc)
            return 0

    def reconcile_node_index(self, source_name: str, *, missing: bool = False) -> None:
        upkeep.reconcile_nodes(self, source_name, missing=missing)

    def rebuild_node_index(self) -> int:
        graph = self.graph_builder.graph
        rows = graph.index_rows()
        written = self.node_index.replace_all(rows)
        graph.take_index_delta()
        logger.info("Graph node index rebuilt: %d nodes", written)
        return written

    def ensure_node_index(self) -> int:
        if self.node_index.count() > 0:
            if self._graph_loaded:
                self.flush_node_index()
            return 0
        self._ensure_persisted_graph_loaded()
        graph = self.graph_builder.graph
        if graph.number_of_nodes() <= 1:
            return 0
        return self.rebuild_node_index()

    def _maybe_checkpoint(
        self,
        source_name: str,
        manifest: dict,
        *,
        on_attempt: Callable[[], None] | None = None,
    ) -> None:
        self._graph_dirty = True
        storage = self.config.storage
        floor = float(getattr(storage, "graph_checkpoint_seconds", 0) or 0)
        if floor <= 0:
            return
        interval = optimal_checkpoint_interval(
            self._last_save_seconds,
            mtbf_seconds=float(getattr(storage, "checkpoint_mtbf_seconds", 0) or 0),
            floor_seconds=floor,
            ceiling_seconds=float(getattr(storage, "graph_checkpoint_max_seconds", 0) or 0),
        )
        if time.monotonic() - self._last_checkpoint < interval:
            return
        if on_attempt is not None:
            on_attempt()
        started = time.monotonic()
        try:
            graph_flush.flush_source(self, source_name)
            with self._sync_mutex:
                self.checkpoint_graph(source_name, manifest)
        except Exception as exc:
            self._last_checkpoint = time.monotonic()
            logger.warning(
                "Checkpoint failed after %.2fs (continuing): %s",
                self._last_checkpoint - started,
                exc,
            )

    def startup(self) -> list[SyncResult]:
        self.paths.ensure()
        self.state.migrate()
        SourceRegistry(self.config, self.state).initialize()
        self.reconcile_embeddings()
        self.ensure_node_index()
        results = []
        due = set(startup_sources(self.enabled_sources(), self.config))
        for source in self.enabled_sources():
            if source.enabled and source.name in due:
                mode: SyncMode = "incremental"
                if self._graph_gap(source.name):
                    logger.info(
                        "Source %s has indexed artifacts missing from the graph "
                        "(interrupted sync?) — repairing instead of re-indexing",
                        source.name,
                    )
                    mode = "repair"
                results.append(self.sync_source(source.name, mode))
        return results

    def reconcile_embeddings(self) -> dict:
        current = embedding_fingerprint(self.config)
        recorded = self.state.get_fingerprint(EMBEDDING_SCOPE)
        previous = embedding_selection.stored_space(
            self.config,
            recorded,
            current,
            width=embedding_selection.stored_width(self.vectors),
            expected=self.config.search.embeddings.dimensions,
        )
        change = embedding_change(previous, current)
        report = {"change": change, "embedded": 0, "dropped": False}

        if change in {"none", "disabled"} or self.vectors is None:
            if change != "none":
                self.state.set_fingerprint(EMBEDDING_SCOPE, current, utc_now())
            return report

        drop_existing = change == "invalidated"
        logger.info(
            "Embedding config %s — re-embedding from stored chunks (drop_existing=%s)",
            change,
            drop_existing,
        )
        report["dropped"] = drop_existing
        report["embedded"] = self.rebuild_vectors(drop_existing=drop_existing)
        self.state.set_fingerprint(EMBEDDING_SCOPE, current, utc_now())
        return report

    def rebuild_vectors(self, drop_existing: bool = False) -> int:
        if self.vectors is None:
            return 0
        if drop_existing:
            self.vectors.reset()
        embedded = 0
        apart = pack_tables.own_index_sources(self.state)
        for artifact in self.state.rows("SELECT id, source_id FROM artifacts ORDER BY id"):
            if artifact["source_id"] in apart:
                continue
            chunks = self.state.rows(
                "SELECT id, text, text_hash FROM chunks WHERE artifact_id=? ORDER BY chunk_index",
                (artifact["id"],),
            )
            if not chunks:
                continue
            embedded += self.vectors.index_artifact(
                str(artifact["source_id"]),
                str(artifact["id"]),
                [dict(chunk) for chunk in chunks],
            )
        self.vectors.flush()
        return embedded

    def heal_vectors(self, source_name: str, report: Any = None) -> int:
        from pheasant.sync.supervision import heal_vectors

        return heal_vectors(self, source_name, report)

    def _graph_gap(self, source_name: str) -> bool:
        graph = self.graph_builder.graph
        for row in self.state.rows(
            "SELECT id FROM artifacts WHERE source_id=? LIMIT 2000", (source_name,)
        ):
            if not graph.has_node(str(row["id"])):
                return True
        return False

    def sync_all(
        self,
        mode: SyncMode = "incremental",
        *,
        max_depth: int | None = None,
        full_scan: bool = False,
        on_progress: ProgressHook | None = None,
        scheduled: bool = False,
    ) -> list[SyncResult]:
        with workspace_scope.pool():
            return self._sync_all(
                mode,
                max_depth=max_depth,
                full_scan=full_scan,
                on_progress=on_progress,
                scheduled=scheduled,
            )

    def _sync_all(
        self,
        mode: SyncMode,
        *,
        max_depth: int | None,
        full_scan: bool,
        on_progress: ProgressHook | None,
        scheduled: bool,
    ) -> list[SyncResult]:
        sources = self.enabled_sources()
        queue = queue_from_config(self.config, self.state)
        if scheduled:
            default = default_interval(self.config, self.state)
            sources = beat_sources(sources, self.state, queue=queue, default_interval=default)
        sources = [s for s in sources if s.sync.pipeline]
        if not sources:
            return [] if queue is None else queue.close() or []
        workers = min(
            len(sources),
            max(1, int(self.config.sync.concurrency.max_parallel_sources or 1)),
        )
        if queue is not None:
            try:
                return self._sync_all_queued(
                    queue,
                    sources,
                    mode,
                    workers=workers,
                    max_depth=max_depth,
                    full_scan=full_scan,
                    on_progress=on_progress,
                )
            finally:
                queue.close()
        if workers == 1:
            return [
                self.sync_source(
                    source.name,
                    mode,
                    max_depth=max_depth,
                    full_scan=full_scan,
                    on_progress=on_progress,
                )
                for source in sources
            ]

        progress_lock = threading.Lock()

        forward_meta = on_progress is not None and _hook_accepts_meta(on_progress)

        def progress_for(source_name: str) -> ProgressHook:
            def source_progress(
                phase: str,
                current: int,
                total: int | None,
                detail: str,
                meta: dict[str, Any] | None = None,
            ) -> None:
                if on_progress is None:
                    return
                with progress_lock:
                    if forward_meta:
                        on_progress(phase, current, total, detail, meta)
                    else:
                        on_progress(phase, current, total, detail)

            return source_progress

        with ThreadPoolExecutor(
            max_workers=workers,
            thread_name_prefix="pheasant-source",
        ) as executor:
            futures = [
                executor.submit(
                    copy_context().run,
                    self.sync_source,
                    source.name,
                    mode,
                    max_depth=max_depth,
                    full_scan=full_scan,
                    on_progress=progress_for(source.name),
                )
                for source in sources
            ]
            return [future.result() for future in futures]

    def _sync_all_queued(
        self,
        queue: Any,
        sources: list[SourceConfig],
        mode: SyncMode,
        *,
        workers: int,
        max_depth: int | None,
        full_scan: bool,
        on_progress: ProgressHook | None,
    ) -> list[SyncResult]:
        import hashlib

        from pheasant.sync.queue import IndexTask, drain, owner_id

        settings = self.config.sync.queue
        progress_lock = threading.Lock()

        forward_meta = on_progress is not None and _hook_accepts_meta(on_progress)

        def progress_for(source_name: str) -> ProgressHook:
            def source_progress(
                phase: str,
                current: int,
                total: int | None,
                detail: str,
                meta: dict[str, Any] | None = None,
            ) -> None:
                if on_progress is None:
                    return
                with progress_lock:
                    if forward_meta:
                        on_progress(phase, current, total, detail, meta)
                    else:
                        on_progress(phase, current, total, detail)

            return source_progress

        published = 0
        unqueued: list[SyncResult] = []
        for source in sources:
            digest = hashlib.sha256(
                f"{self.config.knowledge_base_id}\0{source.name}\0{mode}".encode()
            ).hexdigest()[:24]
            task = IndexTask(
                id=f"idx-{digest}",
                source_id=source.name,
                mode=str(mode),
                payload={"max_depth": max_depth, "full_scan": bool(full_scan)},
                max_attempts=max(1, int(settings.max_attempts or 1)),
            )
            try:
                queue.publish(task)
                published += 1
            except Exception as exc:  # noqa: BLE001 - one source's failure is reported, not fatal
                logger.error("Could not queue %s for indexing: %s", source.name, exc, exc_info=True)
                details = {"error": f"could not queue the index task: {exc}", "task_id": task.id}
                unqueued.append(self._not_indexed(source.name, "queue_unavailable", details))
        log = logger.info if published == len(sources) else logger.warning
        log("Queued %d of %d source(s) for indexing", published, len(sources))

        def run(task: Any) -> SyncResult:
            if (declined := self._admit_index_task(task)) is not None:
                return declined
            with bound_request(sync_requests.request_id_of(task)):
                return self.sync_source(
                    task.source_id,
                    task.mode,  # type: ignore[arg-type]
                    max_depth=task.max_depth,
                    full_scan=task.full_scan,
                    on_progress=progress_for(task.source_id),
                )

        visibility = float(settings.visibility_seconds or 300)
        if workers <= 1:
            results = drain(queue, run, visibility_seconds=visibility)
        else:
            with ThreadPoolExecutor(
                max_workers=workers, thread_name_prefix="pheasant-source"
            ) as executor:
                futures = [
                    executor.submit(
                        copy_context().run,
                        drain,
                        queue,
                        run,
                        owner=owner_id(),
                        visibility_seconds=visibility,
                    )
                    for _ in range(workers)
                ]
                results = [item for future in futures for item in future.result()]
        order = {source.name: position for position, source in enumerate(sources)}
        return sorted(
            [*results, *unqueued], key=lambda result: order.get(result.source_id, len(order))
        )

    def _decide_before_read(
        self,
        mode: SyncMode,
        artifacts: dict[str, Any],
        position: int,
        item: ConnectorItem,
    ) -> _PreparedItem | None:
        previous = artifacts.get(item.relative_path)
        denylist = corpus_policy.denylist_of(self.config)
        refused = corpus_policy.denied_by(item.relative_path, denylist) or corpus_policy.denied_by(
            item.metadata.get("archive_member", ""), denylist
        )
        if refused:
            return _PreparedItem(
                position,
                item,
                previous,
                skipped=True,
                transfer_skipped=True,
                refused_by=refused,
            )
        if self._can_skip_before_read(mode, previous, item):
            return _PreparedItem(
                position,
                item,
                previous,
                skipped=True,
                transfer_skipped=True,
            )
        return None

    def _prepare_item(
        self,
        connector: Any,
        source: SourceConfig,
        mode: SyncMode,
        artifacts: dict[str, Any],
        git_metadata: tuple[str | None, str | None, bool] | None,
        position: int,
        item: ConnectorItem,
    ) -> _PreparedItem:
        previous = artifacts.get(item.relative_path)
        decided = self._decide_before_read(mode, artifacts, position, item)
        if decided is not None:
            return decided
        try:
            payload = connector.read_item(item)
        except ItemNotModified:
            return _PreparedItem(
                position,
                item,
                previous,
                skipped=True,
                transfer_skipped=True,
            )
        except ConnectorUnavailable:
            raise
        except cancel_scope.Stopped:
            raise
        except Exception as exc:  # noqa: BLE001 - one unreadable item is not the source
            return _PreparedItem(
                position,
                item,
                previous,
                skipped=True,
                read_error=f"{type(exc).__name__}: {exc}"[:500],
                read_status=_http_status(exc),
            )
        content_hash = payload.sha256 or item.sha256 or sha256_bytes(payload.content)
        if mode == "incremental" and previous and previous.get("sha256") == content_hash:
            return _PreparedItem(
                position,
                item,
                previous,
                fetched=True,
                skipped=True,
            )
        if payload.sha256 != content_hash:
            payload = replace(payload, sha256=content_hash)
        ready = getattr(connector, "parsed_item", None)
        parsed = (
            ready(item)
            if callable(ready)
            else parse_connector_payload(
                source,
                item,
                payload,
                git_metadata,
                captioner=self.captioner,
                transcriber=self.transcriber,
                extractor=self.extractor,
            )
        )
        if parsed is None:
            return _PreparedItem(position, item, previous, fetched=True)
        if mode == "incremental" and previous and previous.get("sha256") == parsed.sha256:
            return _PreparedItem(
                position,
                item,
                previous,
                parsed=parsed,
                fetched=True,
                skipped=True,
            )
        if mode == "repair" and not self._needs_repair(
            source.name,
            parsed.id,
            parsed.sha256,
            previous,
            len(parsed.chunks),
        ):
            return _PreparedItem(
                position,
                item,
                previous,
                parsed=parsed,
                fetched=True,
                skipped=True,
            )
        return _PreparedItem(
            position,
            item,
            previous,
            parsed=parsed,
            fetched=True,
            media=_media_bytes(parsed, payload.content) if payload.content else None,
        )

    def _remote_precheck(
        self,
        connector: Any,
        source: SourceConfig,
        mode: SyncMode,
        artifacts: dict[str, Any],
        position: int,
        item: ConnectorItem,
    ) -> tuple[_PreparedItem | None, Any]:
        previous = artifacts.get(item.relative_path)
        decided = self._decide_before_read(mode, artifacts, position, item)
        if decided is not None:
            return decided, None
        try:
            payload = connector.read_item(item)
        except ItemNotModified:
            return _PreparedItem(
                position, item, previous, skipped=True, transfer_skipped=True
            ), None
        except (ConnectorUnavailable, cancel_scope.Stopped):
            raise
        except Exception as exc:  # noqa: BLE001 - one unreadable item is not the source
            return _PreparedItem(
                position,
                item,
                previous,
                skipped=True,
                read_error=f"{type(exc).__name__}: {exc}"[:500],
                read_status=_http_status(exc),
            ), None
        content_hash = payload.sha256 or item.sha256 or sha256_bytes(payload.content)
        if mode == "incremental" and previous and previous.get("sha256") == content_hash:
            return _PreparedItem(position, item, previous, fetched=True, skipped=True), None
        if payload.sha256 != content_hash:
            payload = replace(payload, sha256=content_hash)
        return None, payload

    def _finish_remote(
        self,
        source: SourceConfig,
        mode: SyncMode,
        artifacts: dict[str, Any],
        position: int,
        item: ConnectorItem,
        payload: Any,
        parsed: Any,
    ) -> _PreparedItem:
        previous = artifacts.get(item.relative_path)
        if parsed is None:
            return _PreparedItem(position, item, previous, fetched=True)
        if parsed.source_id != source.name or parsed.relative_path != item.relative_path:
            raise ValueError(
                "Remote worker returned an artifact for a different source/item: "
                f"{parsed.source_id}/{parsed.relative_path}"
            )
        expected_hash = payload.sha256 or item.sha256
        if expected_hash is not None and parsed.sha256 != expected_hash:
            raise ValueError(
                f"Remote worker returned the wrong content hash for {item.relative_path}"
            )
        if mode == "incremental" and previous and previous.get("sha256") == parsed.sha256:
            return _PreparedItem(
                position, item, previous, parsed=parsed, fetched=True, skipped=True
            )
        return _PreparedItem(
            position,
            item,
            previous,
            parsed=parsed,
            fetched=True,
            media=_media_bytes(parsed, payload.content),
        )

    def _prepare_batch_remote(
        self,
        pool: Any,
        connector: Any,
        source: SourceConfig,
        mode: SyncMode,
        artifacts: dict[str, Any],
        git_metadata: tuple[str | None, str | None, bool] | None,
        batch: list[tuple[int, ConnectorItem]],
    ) -> list[_PreparedItem]:
        from pheasant.sync.remote_worker import task_payload
        from pheasant.sync.worker_pool import AllWorkersFailed, TaskRejected

        finished: dict[int, _PreparedItem] = {}
        pending: list[tuple[int, ConnectorItem, Any]] = []
        for position, item in batch:
            done, payload = self._remote_precheck(
                connector, source, mode, artifacts, position, item
            )
            if done is None and (
                payload.normalized_text is not None
                or "extension_provenance" in payload.metadata
                or "extension_inputs" in payload.metadata
                or reads_locally(self.extractor, item.relative_path, payload.content)
            ):
                parsed = parse_connector_payload(
                    source, item, payload, git_metadata, extractor=self.extractor
                )
                done = self._finish_remote(source, mode, artifacts, position, item, payload, parsed)
            if done is not None:
                finished[position] = done
            else:
                pending.append((position, item, payload))

        if pending:
            tasks = [
                task_payload(
                    source,
                    item,
                    payload,
                    git_metadata,
                    self.config.ingestion.extractor,
                )
                for _position, item, payload in pending
            ]
            timeout = float(self.config.sync.concurrency.remote_worker_timeout_seconds or 120)
            try:
                parsed_results = pool.prepare_batch(tasks, deadline=time.monotonic() + timeout)
            except (AllWorkersFailed, TaskRejected) as exc:
                cancel_scope.check()
                logger.warning(
                    "Preparing %d file(s) of source %s locally: %s",
                    len(pending),
                    source.name,
                    exc,
                )
                parsed_results = [
                    parse_connector_payload(
                        source,
                        item,
                        payload,
                        git_metadata,
                        captioner=self.captioner,
                        transcriber=self.transcriber,
                        extractor=self.extractor,
                    )
                    for _position, item, payload in pending
                ]
            for (position, item, payload), parsed in zip(pending, parsed_results, strict=True):
                finished[position] = self._finish_remote(
                    source, mode, artifacts, position, item, payload, parsed
                )

        return [finished[position] for position, _item in batch]

    def _prepared_items(
        self,
        connector: Any,
        source: SourceConfig,
        mode: SyncMode,
        artifacts: dict[str, Any],
        git_metadata: tuple[str | None, str | None, bool] | None,
        items: list[ConnectorItem],
        idle: Callable[[], None] | None = None,
    ):
        if not items:
            return
        workers = min(
            len(items),
            pressure.scaled(self.config, int(self.config.sync.concurrency.max_parallel_files or 1)),
        )
        requested_executor = str(self.config.sync.concurrency.file_executor or "thread").lower()
        if workers <= 1 and requested_executor == "thread":
            for position, item in enumerate(items, start=1):
                yield self._prepare_item(
                    connector,
                    source,
                    mode,
                    artifacts,
                    git_metadata,
                    position,
                    item,
                )
            return

        plain_text_source = (
            connector.connector_type == "filesystem"
            and mode != "repair"
            and not bool(getattr(source.taxonomy, "enabled", False))
            and not any(
                {"archive_member", "archive_error"} & item.metadata.keys() for item in items
            )
            and all(_process_safe_text_path(item.relative_path) for item in items)
        )
        process_safe = requested_executor == "process" and plain_text_source
        remote_urls = list(self.config.sync.concurrency.remote_worker_urls or [])
        if requested_executor == "remote":
            from pheasant.sync.remote_worker import _remote_preparation_path

            remote_content_safe = (
                connector.connector_type == "filesystem"
                and mode != "repair"
                and all(
                    _remote_preparation_path(
                        item.relative_path,
                        html_text=bool(self.config.ingestion.extractor.html_text),
                    )
                    for item in items
                )
            )
        else:
            remote_content_safe = False
        remote_safe = requested_executor == "remote" and remote_content_safe and bool(remote_urls)
        remote_token = ""
        if remote_safe:
            from pheasant.sync.remote_worker import configured_token

            remote_token = configured_token(
                self.config.sync.concurrency.remote_worker_token_env,
                self.config.security.service_identity,
            )
        if requested_executor not in {"thread", "process", "remote"}:
            logger.warning(
                "Unknown sync.concurrency.file_executor=%r; using thread workers",
                requested_executor,
            )
        elif requested_executor == "process" and not process_safe:
            logger.info(
                "Source %s needs connector/modal/repair state; using thread workers",
                source.name,
            )
        elif requested_executor == "remote" and not remote_safe:
            logger.warning(
                "Source %s cannot use remote workers (requires URLs and supported text/document "
                "content, not repair); using thread workers",
                source.name,
            )
        if remote_safe:
            yield from self._prepared_items_remote(
                connector,
                source,
                mode,
                artifacts,
                git_metadata,
                items,
                remote_urls,
                remote_token,
                workers,
                idle,
            )
            return

        executor_type = ProcessPoolExecutor if process_safe else ThreadPoolExecutor
        if process_safe:
            workers = min(workers, _process_cpu_capacity())

        with executor_type(
            max_workers=workers,
            **({} if process_safe else {"thread_name_prefix": f"pheasant-file-{source.name}"}),
        ) as executor:
            pending: deque[Future[_PreparedItem] | _PreparedItem] = deque()
            in_flight = 0
            iterator = iter(enumerate(items, start=1))

            def submit(position: int, item: ConnectorItem) -> Future[_PreparedItem]:
                if process_safe:
                    return executor.submit(
                        _prepare_filesystem_item_process,
                        source,
                        mode,
                        git_metadata,
                        position,
                        item,
                        artifacts.get(item.relative_path),
                    )
                return executor.submit(
                    copy_context().run,
                    self._prepare_item,
                    connector,
                    source,
                    mode,
                    artifacts,
                    git_metadata,
                    position,
                    item,
                )

            def fill() -> None:
                nonlocal in_flight
                while in_flight < workers * 2:
                    try:
                        position, item = next(iterator)
                    except StopIteration:
                        return
                    decided = self._decide_before_read(mode, artifacts, position, item)
                    if decided is not None:
                        pending.append(decided)
                    else:
                        pending.append(submit(position, item))
                        in_flight += 1

            try:
                fill()
                while pending:
                    head = pending.popleft()
                    if isinstance(head, Future):
                        in_flight -= 1
                        head = settled(head, idle)
                    yield head
                    fill()
            finally:
                for entry in pending:
                    if isinstance(entry, Future):
                        entry.cancel()

    def _prepared_items_remote(
        self,
        connector: Any,
        source: SourceConfig,
        mode: SyncMode,
        artifacts: dict[str, Any],
        git_metadata: tuple[str | None, str | None, bool] | None,
        items: list[ConnectorItem],
        remote_urls: list[str],
        remote_token: str,
        workers: int,
        idle: Callable[[], None] | None = None,
    ):
        from pheasant.sync.worker_pool import WorkerPool

        concurrency = self.config.sync.concurrency
        batch_size = max(1, int(concurrency.remote_worker_batch_size or 1))
        numbered = list(enumerate(items, start=1))
        batch_byte_budget = 16 * 1024 * 1024
        batches: list[list[tuple[int, ConnectorItem]]] = []
        current_batch: list[tuple[int, ConnectorItem]] = []
        current_bytes = 0
        for numbered_item in numbered:
            item = numbered_item[1]
            estimated_bytes = max(1, int(item.size_bytes or 0))
            is_document = Path(item.relative_path).suffix.lower() in DOCUMENT_EXTENSIONS
            would_overflow = current_batch and current_bytes + estimated_bytes > batch_byte_budget
            document_boundary = current_batch and is_document
            if len(current_batch) >= batch_size or would_overflow or document_boundary:
                batches.append(current_batch)
                current_batch = []
                current_bytes = 0
            current_batch.append(numbered_item)
            current_bytes += estimated_bytes
            if is_document:
                batches.append(current_batch)
                current_batch = []
                current_bytes = 0
        if current_batch:
            batches.append(current_batch)
        pool = WorkerPool(
            remote_urls,
            remote_token,
            timeout=float(concurrency.remote_worker_timeout_seconds or 120),
            transport_name=str(concurrency.worker_transport or "http"),
        )
        try:
            pool.publish_health()
            remote_workers = _remote_inflight_batches(
                workers,
                len(batches),
                len(remote_urls),
                int(getattr(concurrency, "remote_worker_max_inflight_batches", 0) or 0),
            )
            with ThreadPoolExecutor(
                max_workers=remote_workers,
                thread_name_prefix=f"pheasant-remote-{source.name}",
            ) as executor:
                pending: deque[Future[list[_PreparedItem]]] = deque()
                iterator = iter(batches)

                def submit(batch: list[tuple[int, ConnectorItem]]) -> Future[list[_PreparedItem]]:
                    return executor.submit(
                        copy_context().run,
                        self._prepare_batch_remote,
                        pool,
                        connector,
                        source,
                        mode,
                        artifacts,
                        git_metadata,
                        batch,
                    )

                for _ in range(min(len(batches), remote_workers * 2)):
                    try:
                        pending.append(submit(next(iterator)))
                    except StopIteration:
                        break
                try:
                    while pending:
                        yield from settled(pending.popleft(), idle)
                        try:
                            batch = next(iterator)
                        except StopIteration:
                            continue
                        pending.append(submit(batch))
                finally:
                    for future in pending:
                        future.cancel()
        finally:
            pool.publish_health()
            for entry in pool.stats():
                if entry["failures"]:
                    logger.info(
                        "Remote worker %s: %d ok, %d failed%s",
                        entry["endpoint"],
                        entry["successes"],
                        entry["failures"],
                        " (circuit open)" if entry["circuit_open"] else "",
                    )
            pool.close()

    def _ensure_modal_handlers(self, source: Any) -> None:
        if self.extractor is None and source_includes_documents(source):
            self.extractor = extractor_from_config(self.config, source=source)
        self.extractor = attach_fleet_pages(self.extractor, self.config)
        if self.captioner is None and source_includes_images(source):
            self.captioner = captioner_from_config(self.config, source=source)
        if self.transcriber is None and source_includes_audio(source):
            self.transcriber = transcriber_from_config(self.config, source=source)

    @staticmethod
    def _memory_acl(path: Any) -> dict[str, Any] | None:
        try:
            from pheasant.artifacts.store import MemoryStore

            record = MemoryStore(Path(path).parent).load(Path(path))
        except Exception:
            return None
        return {"scope": record.scope, "written_by": record.written_by}

    def _bridge_memory(self) -> None:
        if not self.config.graph.memory_entity_bridging:
            return
        try:
            report = self.graph_builder.add_memory_edges(
                self.state, self.config.memory.about_max_targets
            )
        except Exception:
            logger.warning("memory graph bridge failed; edges not updated", exc_info=True)
            return
        if report.get("records"):
            logger.info(
                "Memory bridged: %s records, %s about edges %s, %s supersedes, %s unbridged",
                report["records"],
                report["about"],
                report.get("by_signal") or {},
                report["supersedes"],
                len(report.get("unbridged") or []),
            )

    def _project_memory_records(self, source: Any) -> None:
        from pheasant.artifacts.projection import refresh

        refresh(self.state, self.config.knowledge_base_id, source)

    _ENRICH_DIRTY_SCOPE = "memory-enrich-dirty:{name}"

    def _finalize_index_state(
        self,
        *,
        source: SourceConfig,
        connector: Any,
        mode: SyncMode,
        manifest: dict[str, Any],
        indexed: int,
        embedded_chunks: int,
        changed_ids: set[str],
        total_items: int,
        report: Callable[[str, int, int | None, str], None],
        embedding_progress: Callable[[int], None],
        enrich: str = "now",
    ) -> int:
        if self.vectors is not None and not meaning.later(self):
            self.vectors.flush(on_progress=embedding_progress, source_id=source.name)
            report(
                "embedding",
                embedded_chunks,
                embedded_chunks,
                f"embedded {embedded_chunks} changed chunk(s)",
            )
        graph_flush.flush_source(self, source.name)
        pruned_vectors = 0
        if self.vectors is not None:
            pruned_vectors = upkeep.prune_vectors(
                self,
                source.name,
                changed=bool(indexed or changed_ids or mode != "incremental"),
            )
        with self._sync_mutex:
            self._project_memory_records(source)
            dirty_scope = self._ENRICH_DIRTY_SCOPE.format(name=source.name)
            kb = self.config.knowledge_base_id
            owed = reconcile.owed(self, source.name)
            deferred_dirty = bool(self.state.get_fingerprint(dirty_scope))
            pending_enrich = (
                deferred_dirty or bool(owed) or reconcile.unlinked(self, kb, source.name)
            )
            linking = enrich != "deferred" and bool(indexed or mode == "full" or pending_enrich)
            graph_changed = bool(indexed or mode == "full")
            manifest["last_indexed_at"] = utc_now()
            manifest["connector"] = {"type": connector.connector_type}
            offload = linking and not deferred_dirty and reconcile.independent(self)
            early = offload or (linking and graph_changed and reconcile.links_later(self))
            link_cut, links_saved = max((row["seq"] for row in owed), default=None), False
            if early:
                report("saving", total_items, total_items, "making the change searchable")
                known = changed_ids if changed_ids or not graph_changed else None
                link_cut = reconcile.make_visible(self, source.name, manifest, mode, known)
                if offload:
                    return pruned_vectors
            if enrich == "deferred":
                if indexed:
                    self.state.set_fingerprint(dirty_scope, "1", utc_now())
            elif linking:
                report("enriching", total_items, total_items, "linking the graph")
                link_mode, inputs = reconcile.link_inputs(mode, changed_ids, owed, deferred_dirty)
                links_saved = enrich_passes.link(self, source.name, link_mode, inputs)
                if pending_enrich and links_saved:
                    self.state.clear_fingerprint(dirty_scope)
        graph_flush.flush_source(self, source.name)
        with self._sync_mutex:
            report(
                "saving",
                total_items,
                total_items,
                "writing the graph and index" if graph_changed else "recording source checkpoint",
            )
            if graph_changed or linking:
                reconcile.save_source_graph(self, source.name)
            else:
                logger.debug("Skipping unchanged graph save for source %s", source.name)
            commit_fence.finish_source(
                self.state,
                kb,
                source.name,
                manifest,
                lance_version=commit_fence.lance_version(self.vectors),
                visible=not early,
            )
            if linking and links_saved:
                reconcile.linked(self, source.name, link_cut)
            return pruned_vectors

    def apply_index_task(self, task: Any, *, on_progress: ProgressHook | None = None) -> SyncResult:
        payload = getattr(task, "payload", None) or {}
        from pheasant.sync.provenance import PAYLOAD_KEY, acting_for
        from pheasant.telemetry.interactions import adopt_trace

        with (
            adopt_trace(payload.get("traceparent")),
            acting_for(payload.get(PAYLOAD_KEY)),
            timings.for_task(task),
            commit_fence.adopt(payload),
        ):
            return self._apply_index_task(task, on_progress=on_progress)

    def _apply_index_task(
        self, task: Any, *, on_progress: ProgressHook | None = None
    ) -> SyncResult:
        operation = str((getattr(task, "payload", None) or {}).get("operation") or "")
        if operation == "recover_links":
            from pheasant.sync.link_recovery import recover

            return recover(self, task)
        if operation in {"project_artifacts", "prune_documents"}:
            from pheasant.sync.mutation_tasks import apply

            return apply(self, task, on_progress)
        if operation == "delete_source":
            return self.remove_source(str(task.source_id), on_progress=on_progress)
        if operation == "replace_source":
            payload = (getattr(task, "payload", None) or {}).get("source")
            if not isinstance(payload, dict):
                raise ValueError("replace_source task is missing its source configuration")
            return self.replace_source(payload, on_progress=on_progress)
        if (declined := self._admit_index_task(task)) is not None:
            return declined
        with bound_request(sync_requests.request_id_of(task)):
            return self._apply_sync_task(task, on_progress=on_progress)

    def _admit_index_task(self, task: Any) -> SyncResult | None:
        return admit_index_task(self, task)

    def _cancelled_before_reading(
        self, source_name: str, cancelled: Any, mode: str, stage: str
    ) -> SyncResult:
        return cancelled_before_reading(self, source_name, cancelled, mode, stage)

    def _apply_sync_task(self, task: Any, *, on_progress: ProgressHook | None = None) -> SyncResult:
        SourceRegistry(self.config, self.state).adopt(str(task.source_id))
        if (skipped := skip_disabled(self, str(task.source_id))) is not None:
            return skipped
        requested_mode = str(task.mode)
        resume_full = bool(
            requested_mode == "full"
            and int(getattr(task, "attempts", 0) or 0) > 1
            and self.state.get_fingerprint(FULL_RESUME_SCOPE.format(name=task.source_id))
            == "checkpointed"
        )
        if resume_full:
            logger.info(
                "Resuming interrupted full sync for %s as a content-addressed delta pass",
                task.source_id,
            )
        with failures.queued(), unchanged.automatic(task):
            result = self.sync_source(
                str(task.source_id),
                "incremental" if resume_full else requested_mode,
                max_depth=task.max_depth,
                full_scan=task.full_scan,
                on_progress=on_progress,
                _resume_interrupted_full=resume_full,
            )
        if resume_full:
            self.state.execute(
                "DELETE FROM sync_fingerprints WHERE scope=?",
                (FULL_RESUME_SCOPE.format(name=task.source_id),),
            )
            return replace(
                result,
                details={
                    **result.details,
                    "requested_mode": "full",
                    "resumed_interrupted_full": True,
                },
            )
        return result

    def remove_source(
        self, source_name: str, *, on_progress: ProgressHook | None = None
    ) -> SyncResult:
        from pheasant.sync.removal import apply_source

        return apply_source(self, source_name, on_progress)

    def replace_source(
        self,
        source_payload: dict[str, Any],
        *,
        on_progress: ProgressHook | None = None,
    ) -> SyncResult:
        updated = PheasantConfig.model_validate({"sources": [source_payload]}).sources[0]
        report = _progress_reporter(on_progress, updated.name)
        report("claimed", 0, 1, f"updating {updated.name}")
        with self._source_write_lock(updated.name):
            with self._sync_mutex:
                self._ensure_persisted_graph_loaded()
                self.graph_builder.remove_source_content(updated.name)
                self.flush_node_index()
                self.graph_store.save(
                    self.config.knowledge_base_id,
                    self.graph_builder.graph,
                )
                self.manifests.delete(updated.name)
                self.state.delete_source_artifacts(updated.name)
                self.state.delete_source_checkpoint(updated.name)
                SourceRegistry(self.config, self.state).register_source(updated)
                self.config.sources = [s for s in self.config.sources if s.name != updated.name]
                self.config.sources.append(updated)
        nodes, edges = self._graph_counts()
        report("saving", 1, 1, f"updated {updated.name}")
        return SyncResult(updated.name, 0, 0, nodes, edges, "updated")

    def sync_source(
        self,
        source_name: str,
        mode: SyncMode = "incremental",
        *,
        max_depth: int | None = None,
        full_scan: bool = False,
        on_progress: ProgressHook | None = None,
        _resume_interrupted_full: bool = False,
        enrich: str = "now",
    ) -> SyncResult:
        from pheasant.telemetry.sync_trace import traced
        from pheasant.telemetry.usage import channel

        with (
            channel("indexing"),
            workspace_scope.pool(),
            timings.recording(self, source_name, mode),
            embedding_spaces.prepared(self, source_name),
        ):
            self._follow_ups.discard(source_name)
            result = failures.contained(
                self,
                source_name,
                lambda: traced(
                    source_name,
                    mode,
                    on_progress,
                    lambda hook: self._sync_source(
                        source_name,
                        mode,
                        max_depth=max_depth,
                        full_scan=full_scan,
                        on_progress=hook,
                        _resume_interrupted_full=_resume_interrupted_full,
                        enrich=enrich,
                    ),
                ),
            )
            if source_name in self._follow_ups:
                result = follow_up.run(self, source_name, mode, result, on_progress, enrich, traced)
            post_sync.run(self, source_name, mode, result)
            return result

    def _metered_workspace(self, source_name: str) -> str:
        from pheasant.persistence import workspace_rls
        from pheasant.telemetry.usage import workspace_token

        if "~" not in source_name:
            return ""
        kb = source_name.split("~", 1)[0]
        known = self.__dict__.setdefault("_workspaces_by_kb", {})
        if kb not in known:
            default = self.config.knowledge_base_id
            known[kb] = workspace_token(workspace_rls.workspace_of_kb(self.state, kb, default))
        return known[kb]

    def region_searcher(self) -> Any:
        return follow_up.region_searcher(self)

    def _sync_source(self, source_name: str, *args: Any, **kwargs: Any) -> SyncResult:
        from pheasant.persistence import workspace_scope

        with workspace_scope.system():
            mode = args[0] if args else "incremental"
            switched = pack_switch.run(self, source_name, mode, kwargs)
            if switched is not None:
                return switched
            return self._sync_source_as_system(source_name, *args, **kwargs)

    def _sync_source_as_system(
        self,
        source_name: str,
        mode: SyncMode = "incremental",
        *,
        max_depth: int | None = None,
        full_scan: bool = False,
        on_progress: ProgressHook | None = None,
        _resume_interrupted_full: bool = False,
        enrich: str = "now",
        _follow_up: bool = False,
    ) -> SyncResult:
        report = _progress_reporter(on_progress, source_name)
        failures.reading()
        if mode not in SYNC_MODES:
            raise ValueError(f"Unsupported sync mode: {mode}")
        source = self.config.effective_source(
            self._source(source_name), max_depth=max_depth, full_scan=full_scan
        )
        if not source.sync.pipeline:
            logger.info("%s: sync skipped, its pipeline was deleted", source_name)
            return SyncResult(source_name, 0, 0, 0, 0, "skipped", {"reason": "pipeline deleted"})
        waits = meaning.later(self)
        if full := limits.blocks(self.config, self.state, mode, source_name, meaning_waits=waits):
            return SyncResult(source_name, 0, 0, 0, 0, "skipped", full)
        self._ensure_modal_handlers(source)
        fingerprint = source_fingerprint(source, self.config.ingestion.extractor, state=self.state)
        slow_sync_s = float(os.environ.get("PHEASANT_TEST_SLOW_SYNC_MS", "0") or 0) / 1000.0
        with (
            self.commit_meter.busy(),
            self._source_write_lock(source.name) as lease_owner,
            pack_switch.running(self, source.name, lease_owner) as run,
        ):
            if needs_rebuild(self.state, source.name, fingerprint, mode, _resume_interrupted_full):
                logger.info("Source %s needs a rebuild, escalating %s to full", source.name, mode)
                mode = "full"
            remote_state: dict[str, Any] | None = None
            if source.type.value == "repository":
                if not run.predecessor_died and (
                    held := unchanged.commit_held(self, source, mode, fingerprint)
                ):
                    return unchanged.finish(self, source, held, utc_now(), report)
                from pheasant.connections import for_source
                from pheasant.targets import TargetError, refresh_managed_repository

                report("fetching", 0, None, f"checking the remote for {source.name}")
                try:
                    with for_source(source):
                        remote_state = refresh_managed_repository(source)
                except TargetError as exc:
                    self.state.mark_source_status(source.name, "remote_error")
                    logger.error("Remote update failed for %s: %s", source.name, exc)
                    raise
            if mode == "repair":
                upkeep.mend(self, source.name)
            if run.predecessor_died or mode == "repair":
                failures.writing()
                self.reconcile_node_index(source.name, missing=True)
                self.heal_vectors(source.name, report)
            if (early := run.poll(force=True)) is not None:
                return self._cancelled_before_reading(source.name, early, mode, "starting")
            connector = connector_for_source(source, self.state)
            connector.media_store = self.media_store
            connector.region_config = self.config
            connector.region_searcher = self.region_searcher
            connector.following_up = _follow_up
            if callable(attach := getattr(connector, "attach_engine", None)):
                attach(self)
            if mode == "validate_only":
                health = connector.validate()
                status = "validated" if health.ok else health.status
                self.state.mark_source_status(source.name, status)
                graph_nodes, graph_edges = self._graph_counts()
                return SyncResult(
                    source.name,
                    0,
                    0,
                    graph_nodes,
                    graph_edges,
                    status,
                    {
                        "connector_type": connector.connector_type,
                        "item_count": health.item_count,
                        "checked_items": health.checked_items,
                        "errors": health.errors,
                        "checkpoint": health.checkpoint,
                        **({"repository": remote_state} if remote_state else {}),
                    },
                )
            started_at = utc_now()
            details_extra: dict = {"repository": remote_state} if remote_state is not None else {}
            manifest = self.manifests.load(source.name)
            artifacts = manifest.setdefault("artifacts", {})
            connector.begin_sync(mode)
            if source.type in FILESYSTEM_SOURCE_TYPES and not source.path.exists():
                return self._not_indexed(
                    source.name,
                    "path_missing",
                    {
                        "connector_type": connector.connector_type,
                        "error": (
                            f"source path does not exist in this environment: "
                            f"{source.path}. If pheasant runs in a container, "
                            f"ensure this path is mounted into the container."
                        ),
                    },
                )
            report("listing", 0, None, f"listing {source.name}")
            connector.listing_progress = report
            try:
                items = connector.list_items()
            except SyncBudgetExceeded as exc:
                return self._not_indexed(
                    source.name,
                    "limit_exceeded",
                    {
                        "connector_type": connector.connector_type,
                        "error": str(exc),
                        "scan": exc.report.as_dict(),
                    },
                )
            except Exception:
                if (early := run.poll(force=True)) is not None:
                    return self._cancelled_before_reading(source.name, early, mode, "listing")
                raise
            if (early := run.poll(force=True)) is not None:
                return self._cancelled_before_reading(source.name, early, mode, "listing")
            mode = attached.gentle(self, source.name, mode)
            cleared = mode == "full"
            if source.type in FILESYSTEM_SOURCE_TYPES and (cleared or not artifacts):
                items = file_order.useful_first(items)
            if cleared:
                failures.writing()
                graph_flush.clear_source(
                    self, source.name, FULL_RESUME_SCOPE.format(name=source.name)
                )
                manifest = {"source_id": source.name, "artifacts": {}}
                artifacts = manifest["artifacts"]
            items, held = archived.admit(self.state, source.name, items)
            held_out = {"archived_documents": len(held)} if held else {}
            details_extra.update(held_out, **getattr(connector, "listing_details", {}))
            details_extra.update(
                permissions.refresh(self.state, source.name, connector.connector_type, items)
            )
            skipped = 0
            fetched = 0
            transfer_skipped = 0
            refused: list[tuple[str, str]] = []
            guard = GuardPass.for_source(self, source, connector)
            unreadable = ReadFailures(source.name)
            git_metadata = git_state(source.path) if source.type.value == "repository" else None
            if remote_state is not None:
                indexed_commit = git_metadata[1] if git_metadata else None
                remote_state["indexed_commit"] = indexed_commit
                remote_state["fresh"] = bool(
                    indexed_commit
                    and indexed_commit == remote_state.get("local_commit")
                    and indexed_commit == remote_state.get("remote_commit")
                )
            total_items = len(items)
            if cleared or not artifacts:
                lanes.expect(self.state, source.name, total_items)
            report("preparing", 0, total_items, f"queued {total_items} item(s)")
            embedding_completed = 0

            def embedding_progress(completed: int) -> None:
                nonlocal embedding_completed
                embedding_completed += completed
                report(
                    "embedding",
                    embedding_completed,
                    None,
                    f"embedded {embedding_completed} changed chunk(s)",
                )

            batch = PageBatches(
                self,
                source,
                manifest,
                report,
                total_items,
                embedding_progress,
                fresh=cleared,
                pages=1 if slow_sync_s else PAGES,
            )
            prepared_items = self._prepared_items(
                connector,
                source,
                mode,
                dict(artifacts),
                git_metadata,
                items,
                idle=lambda: batch.commit() if run.poll() is None else None,
            )
            processed: set[str] = set()
            stopped: list[SyncCancelled] = []
            for prepared in cancellable(prepared_items, run, processed, stopped):
                position = prepared.position
                item = prepared.item
                fetched += int(prepared.fetched)
                skipped += int(prepared.skipped and not prepared.read_error)
                transfer_skipped += int(prepared.transfer_skipped)
                item_failures = unreadable.note(prepared)
                if prepared.refused_by:
                    refused.append((item.relative_path, prepared.refused_by))
                    logger.warning(
                        "%s: refused %s — matches readiness.corpus_denylist pattern %r",
                        source.name,
                        item.relative_path,
                        prepared.refused_by,
                    )
                report(
                    "preparing",
                    position,
                    total_items,
                    item.relative_path,
                    indexed=batch.indexed,
                    skipped=skipped,
                    bytes_done=batch.indexed_bytes,
                    failed=len(unreadable),
                    **({"failures": item_failures} if item_failures else {}),
                )
                parsed = prepared.parsed
                if prepared.skipped or parsed is None:
                    continue
                if (parsed := guard.screen(parsed, artifacts)) is None:
                    continue
                now = utc_now()
                acl_raw = (item.metadata or {}).get("acl")
                acl_kind = connector.connector_type
                if getattr(source.type, "value", source.type) in {"memory", "artifact"}:
                    acl_kind = "memory"
                    acl_raw = self._memory_acl(parsed.path)
                elif source.name == "artifacts":
                    from pheasant.artifacts.access import saved_acl

                    acl_kind = "artifact"
                    acl_raw = saved_acl(
                        self.state, self.config.knowledge_base_id, parsed.relative_path
                    )
                acl_doc = permissions.normalize_acl(acl_kind, acl_raw)
                artifact_row = {
                    "acl": json.dumps(acl_doc, sort_keys=True) if acl_doc else None,
                    "id": parsed.id,
                    "source_id": parsed.source_id,
                    "type": parsed.type,
                    "path": str(parsed.path),
                    "relative_path": parsed.relative_path,
                    "mime_type": parsed.mime_type,
                    "size_bytes": parsed.size_bytes,
                    "sha256": parsed.sha256,
                    "mtime": parsed.mtime,
                    "git_branch": parsed.git_branch,
                    "git_commit": parsed.git_commit,
                    "last_indexed_at": now,
                    "status": "indexed",
                }
                chunk_rows = [
                    {
                        "id": (
                            f"chunk:{source.name}:{parsed.relative_path}:"
                            f"sha256={chunk.text_hash}:chunk={chunk.index:04d}"
                        ),
                        "artifact_id": parsed.id,
                        "source_id": source.name,
                        "chunk_index": chunk.index,
                        "heading_path": chunk.heading_path,
                        "start_line": chunk.start_line,
                        "end_line": chunk.end_line,
                        "text": chunk.text,
                        "text_hash": chunk.text_hash,
                        "summary": chunk.text[:240],
                        "token_estimate": chunk.token_estimate,
                        "page_start": chunk.page_start,
                        "page_end": chunk.page_end,
                    }
                    for chunk in parsed.chunks
                ]
                if prepared.media is not None and guard.keep_media:
                    self.media_store.put(parsed.sha256, stored_suffix(parsed) or "", prepared.media)
                if not self._graph_loaded:
                    report(
                        "loading_graph",
                        position,
                        total_items,
                        "loading the knowledge graph",
                        indexed=batch.indexed,
                        skipped=skipped,
                        bytes_done=batch.indexed_bytes,
                    )
                prepared_at = timings.stamp()
                report(
                    "indexing",
                    position,
                    total_items,
                    parsed.relative_path,
                    indexed=batch.indexed,
                    skipped=skipped,
                    bytes_done=batch.indexed_bytes,
                )
                batch.skipped = skipped
                batch.add(
                    Page(
                        position,
                        item.identity,
                        parsed,
                        item.metadata,
                        artifact_row,
                        chunk_rows,
                        prepared_at,
                    )
                )
                serve_yield()
                if slow_sync_s:
                    time.sleep(slow_sync_s)
            if not stopped and (late := run.poll(force=True)) is not None:
                stopped.append(late)
            if not stopped:
                batch.commit()
                if (late := run.poll(force=True)) is not None:
                    stopped.append(late)
            processed -= batch.discard()
            indexed, changed_ids = batch.indexed, batch.changed_ids
            embedded_chunks = batch.embedded_chunks
            if stopped:
                return finish_cancelled(
                    self,
                    stopped[0],
                    source=source,
                    connector=connector,
                    mode=mode,
                    manifest=manifest,
                    items=items,
                    processed=processed,
                    counts={
                        "indexed": indexed,
                        "skipped": skipped,
                        "fetched": fetched,
                        "transfer_skipped": transfer_skipped,
                    },
                    started_at=started_at,
                    report=report,
                    embedding_progress=embedding_progress,
                    details=details_extra,
                )
            unreadable.require_some_read(total_items)
            failures.writing()
            details_extra.update(unreadable.details())
            if rescue_details := getattr(connector, "rescue_details", None):
                details_extra.update(rescue_details(items))
            readable_share = read_health.percent(total_items - len(unreadable), len(unreadable))
            outcome = read_health.status_for(readable_share)
            if len(unreadable):
                details_extra["readable_percent"] = readable_share
            removed = archived.prune(self, source.name, artifacts)
            removed += guard.finish(artifacts, details_extra)
            if removed := removed + prune_vanished(self, source.name, connector, items, artifacts):
                details_extra["removed_artifacts"] = removed
            history_pass.finish(self, source.name, mode, guard)
            pruned_vectors = self._finalize_index_state(
                source=source,
                connector=connector,
                mode=mode,
                manifest=manifest,
                indexed=indexed + removed,
                embedded_chunks=embedded_chunks,
                changed_ids=changed_ids,
                total_items=total_items,
                report=report,
                embedding_progress=embedding_progress,
                enrich=enrich,
            )
            self.reconcile_node_index(source.name)
            self.state.set_fingerprint(
                SOURCE_SCOPE.format(name=source.name), fingerprint, utc_now()
            )
            if mode == "full":
                self.state.execute(
                    "DELETE FROM sync_fingerprints WHERE scope=?",
                    (FULL_RESUME_SCOPE.format(name=source.name),),
                )
            if indexed or removed or mode == "full":
                report(
                    "snapshotting",
                    total_items,
                    total_items,
                    "preserving the published graph generation",
                )
                snapshot_after_sync(self)
            now = utc_now()
            cursor, high_watermark = connector.checkpoint_from_items(items)
            high_watermark.update({"indexed_artifacts": indexed, "skipped_artifacts": skipped})
            if getattr(connector, "_delta_active", False):
                high_watermark["read_failures"] = len(unreadable)
            if remote_state is not None:
                high_watermark["repository"] = remote_state
            connector.set_checkpoint(cursor, high_watermark, outcome)
            if remote_state is not None:
                unchanged.listed(self.state, source.name)
            self.state.mark_source_indexed(source.name, now, outcome)
            if self.vectors is not None:
                details_extra.update(
                    {
                        "embedded_chunks": embedded_chunks,
                        "pruned_vectors": pruned_vectors,
                        "reused_vectors": self.vectors.take_reused(source.name),
                        **({"owed_chunks": batch.owed_chunks} if meaning.later(self) else {}),
                    }
                )
            if (trace := _current_sync_trace()) is not None:
                details_extra.update(trace_id=trace.trace_id, stage_seconds=trace.stage_seconds())
            self.state.append_sync_event(
                self.state.new_sync_event_id(),
                source.name,
                "sync.completed",
                outcome,
                started_at,
                now,
                {
                    "mode": mode,
                    "connector_type": connector.connector_type,
                    "fetched": fetched,
                    "skipped": transfer_skipped,
                    "indexed_artifacts": indexed,
                    "skipped_artifacts": skipped,
                    **details_extra,
                },
            )
            capacity = self._graph_capacity_notice()
            if capacity:
                details_extra = {**details_extra, "capacity": capacity}
            if getattr(connector, "follow_up", False):
                self._follow_ups.add(source.name)
            graph_nodes, graph_edges = self._graph_counts()
            return SyncResult(
                source.name,
                indexed,
                skipped,
                graph_nodes,
                graph_edges,
                outcome,
                {
                    "connector_type": connector.connector_type,
                    "fetched": fetched,
                    "skipped": transfer_skipped,
                    "checkpoint": self.state.get_source_checkpoint(source.name),
                    **corpus_policy.refusal_details(refused),
                    **details_extra,
                },
            )

    @contextmanager
    def _source_write_lock(self, source_name: str) -> Iterator[str]:
        if (held := pack_switch.held(source_name)) is not None:
            with writing(source_name):
                yield held.owner
            return
        timeout = float(self.config.sync.concurrency.lock_timeout_seconds or 0)
        lease = SourceLease(self.state, source_name)
        lease.acquire(wait_timeout_s=timeout)
        try:
            with (
                source_lock(self.paths.locks, source_name, timeout_s=timeout),
                writing(source_name),
                commit_fence.source_pass(self.state),
            ):
                yield lease.owner
        finally:
            lease.release()

    def _graph_capacity_notice(self) -> dict[str, Any] | None:
        limit = getattr(self.config.graph, "max_nodes", None)
        if not limit:
            return None
        nodes, _edges = self._graph_counts()
        if nodes <= int(limit):
            return None
        projected_bytes = int(nodes * RSS_BYTES_PER_NODE / GRAPH_SHARE_OF_RSS)
        projected_gb = projected_bytes / 1e9
        notice = {
            "nodes": nodes,
            "max_nodes": int(limit),
            "projected_rss_bytes": projected_bytes,
            "projected_rss_gb": round(projected_gb, 2),
            "advice": (
                "This graph has outgrown what one region holds comfortably. Split the "
                "corpus across several pheasant regions and let the router fan out "
                "(see docs/how-to/capacity-planning.md); raising graph.max_nodes "
                "silences this without changing the cost."
            ),
        }
        logger.warning(
            "Graph is %d nodes, past graph.max_nodes=%d (~%.1f GB RSS). %s",
            nodes,
            int(limit),
            projected_gb,
            notice["advice"],
        )
        return notice

    @property
    def stats(self) -> dict[str, int]:
        nodes, edges = self._graph_counts()
        return {
            "node_count": nodes,
            "edge_count": edges,
            "artifact_count": int(self.state.rows("SELECT COUNT(*) AS c FROM artifacts")[0]["c"]),
            "chunk_count": int(self.state.rows("SELECT COUNT(*) AS c FROM chunks")[0]["c"]),
        }

    def vector_searcher(self) -> VectorSearcher | None:
        if self.vectors is None:
            return None
        return VectorSearcher(self.vectors.embedder, self.vectors.store, self.state)

    def search_context(self, query: str, max_results: int = 10) -> dict:
        from pheasant.search.hybrid import HybridSearch
        from pheasant.search.ranking import resolver_for
        from pheasant.search.text_store import SearchStore

        return HybridSearch(
            SearchStore(self.state, ranking=resolver_for(self.config, self.state)),
            vector=self.vector_searcher(),
            wasm_relationship_search=self.config.search.wasm_relationship_search,
        ).search_context(
            self.config.knowledge_base_id,
            query,
            max_results=max_results,
        )

    def scan_source(
        self,
        source_name: str,
        *,
        max_depth: int | None = None,
        full_scan: bool = False,
    ) -> dict:
        source = self.config.effective_source(
            self._source(source_name), max_depth=max_depth, full_scan=full_scan
        )
        configured = WalkBudget.from_settings(source.limits)
        if source.type not in FILESYSTEM_SOURCE_TYPES:
            return {
                "source_id": source.name,
                "type": source.type.value,
                "scannable": False,
                "reason": "scan estimates filesystem sources; this source pulls from a service.",
            }
        if not source.path.exists():
            return {
                "source_id": source.name,
                "type": source.type.value,
                "scannable": False,
                "reason": f"source path does not exist in this environment: {source.path}",
            }
        report = walk_source(
            source.path,
            include=source.include,
            exclude=source.exclude,
            max_depth=source.max_depth,
            budget=WalkBudget(
                max_files=None,
                max_file_size_bytes=configured.max_file_size_bytes,
                max_total_bytes=None,
            ),
            follow_symlinks=bool(getattr(source.limits, "follow_symlinks", False)),
        )
        would_exceed = []
        if configured.max_files is not None and report.file_count > configured.max_files:
            would_exceed.append(f"max_files ({report.file_count} > {configured.max_files})")
        over_total = (
            configured.max_total_bytes is not None
            and report.total_bytes > configured.max_total_bytes
        )
        if over_total:
            would_exceed.append(
                f"max_total_mb ({report.total_bytes // (1024 * 1024)} > "
                f"{configured.max_total_bytes // (1024 * 1024)})"
            )
        return {
            "source_id": source.name,
            "type": source.type.value,
            "path": str(source.path),
            "scannable": True,
            **report.as_dict(),
            "depth_options": aggregate_depth_counts(report),
            "limits": {
                "max_files": configured.max_files,
                "max_file_size_mb": (
                    configured.max_file_size_bytes // (1024 * 1024)
                    if configured.max_file_size_bytes
                    else None
                ),
                "max_total_mb": (
                    configured.max_total_bytes // (1024 * 1024)
                    if configured.max_total_bytes
                    else None
                ),
            },
            "would_exceed": would_exceed,
            "would_sync": not would_exceed,
            "projection": project_capacity(
                report.file_count,
                report.total_bytes,
                embedding_dimensions=(
                    self.config.search.embeddings.dimensions
                    if self.config.search.embeddings.enabled
                    else 0
                ),
                max_nodes_per_shard=self.config.graph.max_nodes or 1_500_000,
            ).as_dict(),
            "evaluation_projection": (
                self._evaluation_projection() if self.config.evaluation.enabled else None
            ),
        }

    def _evaluation_projection(self) -> dict[str, Any]:
        from pheasant.capacity import project_evaluation

        settings = self.config.evaluation
        variant_flags = (
            settings.variants.memory_content,
            settings.variants.alias_only,
            settings.variants.preference_only,
            settings.variants.exclusion_only,
            settings.variants.full_memory,
        )
        variants = 1 + sum(1 for enabled in variant_flags if enabled)
        cohort_flags = (
            settings.cohorts.anchor,
            settings.cohorts.rolling,
            settings.cohorts.learned,
            settings.cohorts.temporal_holdout,
            settings.cohorts.control,
            settings.cohorts.synthetic_invariants,
        )
        cohorts = max(1, sum(1 for enabled in cohort_flags if enabled))
        runs_per_day = (
            86400.0 / max(1.0, float(settings.minimum_interval_seconds))
            if settings.on_material_snapshot
            else 1.0
        )
        return project_evaluation(
            min(
                int(settings.cohorts.maximum_queries_per_cohort),
                int(settings.maximum_queries_per_run),
            ),
            variants=variants,
            cohorts=cohorts,
            runs_per_day=runs_per_day,
            embeddings_enabled=bool(self.config.search.embeddings.enabled),
            max_stored_per_query_results=int(settings.maximum_stored_per_query_results),
        ).as_dict()

    def _source(self, name: str) -> SourceConfig:
        if self.state.source_removed(name):
            raise KeyError(f"Removed source: {name}")
        for source in self.config.sources:
            if source.name == name:
                return source
        row = self.state.get_source(name)
        if row and row.get("config_json"):
            payload = json.loads(row["config_json"])
            resolved = PheasantConfig.model_validate({"sources": [payload]}).sources[0]
            self.config.sources.append(resolved)
            return resolved
        raise KeyError(f"Unknown source: {name}")

    def enabled_sources(self) -> list[SourceConfig]:
        sources = [
            source
            for source in self.config.sources
            if source.enabled and not self.state.source_removed(source.name)
        ]
        seen = {source.name for source in sources}
        registry = SourceRegistry(self.config, self.state)
        for row in registry.list_sources(enabled=True, limit=100_000):
            name = str(row.get("id") or row.get("name") or "")
            if not name or name in seen:
                continue
            try:
                source = self._source(name)
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                logger.warning("Ignoring invalid registered source %s", name, exc_info=True)
                continue
            if source.enabled:
                sources.append(source)
                seen.add(source.name)
        return sources

    def _can_skip_before_read(
        self,
        mode: SyncMode,
        previous: dict | None,
        item: ConnectorItem,
    ) -> bool:
        return (
            mode == "incremental"
            and previous is not None
            and item.sha256 is not None
            and previous.get("sha256") == item.sha256
        )

    def _needs_repair(
        self,
        source_id: str,
        artifact_id: str,
        sha256: str,
        previous: dict | None,
        expected_chunks: int,
    ) -> bool:
        if not previous or previous.get("sha256") != sha256:
            return True
        state = self.state.artifact_state(source_id, artifact_id)
        if state is None:
            return True
        self._ensure_persisted_graph_loaded()
        if not self.graph_builder.graph.has_node(artifact_id):
            return True
        return (
            state.get("sha256") != sha256
            or state.get("status") != "indexed"
            or int(state.get("chunk_count") or 0) < expected_chunks
        )
