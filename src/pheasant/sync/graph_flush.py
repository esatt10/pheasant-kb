from __future__ import annotations

import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

YIELD_SECONDS = 0.005

BATCH = 500


def flush_source(engine: Any, source_name: str, *, batch: int | None = None) -> int:
    batch = batch or BATCH
    written = 0
    kb = engine.config.knowledge_base_id
    while True:
        with engine._sync_mutex:
            graph = engine.graph_builder.graph
            if graph.pending_for(source_name) <= batch:
                break
            engine.graph_store.save(kb, graph, source_name, limit=batch)
            written += 1
        time.sleep(YIELD_SECONDS)
    while True:
        with engine._sync_mutex:
            graph = engine.graph_builder.graph
            if graph.index_pending_for(source_name) <= batch:
                return written
            upserts, removals = graph.take_index_delta(source_name, batch)
            try:
                engine.node_index.apply(upserts, removals)
            except Exception:  # noqa: BLE001 - a cache: the next rebuild restores it
                logger.warning("Could not update the graph node index", exc_info=True)
            written += 1
        time.sleep(YIELD_SECONDS)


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
