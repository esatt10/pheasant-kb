from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from pheasant.telemetry.sync_trace import beat

logger = logging.getLogger(__name__)

YIELD_SECONDS = 0.005

BATCH = 500

HOLD_SECONDS = 0.1


def flush_source(
    engine: Any,
    source_name: str,
    *,
    batch: int | None = None,
) -> int:
    batch = batch or BATCH
    kb = engine.config.knowledge_base_id

    def save(graph: Any, keys: set[Any]) -> None:
        engine.graph_store.save(kb, graph, source_name, only=keys)

    def index(graph: Any, keys: set[Any]) -> None:
        upserts, removals = graph.take_index_delta(source_name, only=keys)
        try:
            engine.node_index.apply(upserts, removals)
        except Exception:  # noqa: BLE001 - a cache: the next rebuild restores it
            logger.warning("Could not update the graph node index", exc_info=True)

    written = _drain(engine, source_name, "pending_keys", save, batch)
    return written + _drain(engine, source_name, "index_pending_keys", index, batch)


def _drain(
    engine: Any,
    source_name: str,
    listing: str,
    write: Callable[[Any, set[Any]], None],
    batch: int,
) -> int:
    written = 0
    while True:
        with engine._sync_mutex:
            keys = getattr(engine.graph_builder.graph, listing)(source_name)
        if len(keys) <= batch:
            return written
        for start in range(0, len(keys) - batch, batch):
            with engine._sync_mutex:
                write(engine.graph_builder.graph, set(keys[start : start + batch]))
            written += 1
            beat()
            time.sleep(YIELD_SECONDS)


def add_artifact(engine: Any, source: Any, parsed: Any) -> Any:
    return add_artifacts(engine, source, [parsed])[0]


def add_artifacts(engine: Any, source: Any, documents: list[Any]) -> list[Any]:
    builder = engine.graph_builder
    enrichments = [builder.enrich_artifact(source, parsed) for parsed in documents]
    steps = None
    while True:
        with engine._sync_mutex:
            engine._ensure_persisted_graph_loaded()
            if steps is None:
                steps = engine.graph_builder.documents_steps(source, documents, enrichments)
            finished = _advance(steps, time.monotonic() + HOLD_SECONDS)
        beat()
        if engine._row_working_set:
            flush_source(engine, source.name)
        time.sleep(YIELD_SECONDS)
        if finished:
            return enrichments


def _advance(steps: Any, until: float) -> bool:
    while True:
        try:
            next(steps)
        except StopIteration:
            return True
        if time.monotonic() >= until:
            return False


def clear_source(
    engine: Any, source_name: str, resume_scope: str, *, batch: int | None = None
) -> None:
    from pheasant.ingestion.pipeline import utc_now

    batch = batch or BATCH
    engine.state.set_fingerprint(resume_scope, "starting", utc_now())
    engine.state.delete_source_artifacts(source_name)
    builder = engine.graph_builder
    kb = engine.config.knowledge_base_id
    with engine._sync_mutex:
        engine._ensure_persisted_graph_loaded()
        ids = _source_node_ids(builder, source_name)
    for start in range(0, len(ids), batch):
        with engine._sync_mutex:
            builder.graph.remove_nodes_from(ids[start : start + batch])
            if engine.graph_store.rows is not None:
                engine.graph_store.save(kb, builder.graph, source_name, limit=batch)
        time.sleep(YIELD_SECONDS)
    with engine._sync_mutex:
        builder.prune_orphan_source_type_hubs()
    flush_source(engine, source_name, batch=batch)
    engine.state.set_fingerprint(resume_scope, "cleared", utc_now())


def _source_node_ids(builder: Any, source_name: str) -> list[str]:
    source_node = f"source:{builder.kb_id}:{source_name}"
    by_source = getattr(builder.graph, "source_node_ids", None)
    if by_source is not None:
        return [*by_source(source_name), source_node]
    with builder.graph.reading():
        return [
            node_id
            for node_id, attrs in builder.graph.iter_nodes()
            if attrs.get("source_id") == source_name or node_id == source_node
        ]
