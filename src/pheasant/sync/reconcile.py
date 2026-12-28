from __future__ import annotations

import time
from typing import Any

from pheasant.graph import entity_registry
from pheasant.ingestion.pipeline import utc_now
from pheasant.persistence import commit_fence, reconcile_outbox
from pheasant.sync.partitions import partition_of


def links_later(engine: Any) -> bool:
    return bool(engine.config.sync.queue.enabled)


def independent(engine: Any) -> bool:
    from pheasant.sync.link_recovery import enabled

    mark = commit_fence.MARK.get()
    return bool(
        engine._row_working_set
        and commit_fence.FENCE.get()
        and mark
        and mark.stream_seq
        and enabled(engine.config)
    )


def owed(engine: Any, source_name: str) -> list[dict[str, Any]]:
    if not links_later(engine):
        return []
    return reconcile_outbox.owed(engine.state, engine.config.knowledge_base_id, source_name)


def unlinked(engine: Any, kb_id: str, source_name: str) -> bool:
    return entity_registry.owes_whole(engine.state, kb_id, source_name)


def link_inputs(
    mode: str, changed: set[str], owed_rows: list[dict[str, Any]], deferred: bool = False
) -> tuple[str, set[str]]:
    if mode == "full" or deferred:
        return "full", changed
    inputs = changed.copy()
    for row in owed_rows:
        if row.get("mode") == "full" or row.get("changed") is None:
            return "full", changed
        inputs.update(row["changed"])
        if len(inputs) > reconcile_outbox.MAX_CHANGED:
            return "full", changed
    return mode, inputs


def save_source_graph(engine: Any, source_name: str, *, isolated: bool = False) -> None:
    if not isolated:
        engine.flush_node_index(source_name)
    engine.graph_store.save(
        engine.config.knowledge_base_id, engine.graph_builder.graph, source_name
    )
    if isolated:
        engine.flush_node_index(source_name)
    engine._graph_dirty = engine.graph_builder.graph.owes_graph_delta()
    engine._last_checkpoint = time.monotonic()


def make_visible(
    engine: Any,
    source_name: str,
    manifest: dict[str, Any],
    mode: str,
    changed_ids: Any,
) -> int | None:
    kb = engine.config.knowledge_base_id
    save_source_graph(engine, source_name)
    return commit_fence.finish_source(
        engine.state,
        kb,
        source_name,
        manifest,
        lance_version=commit_fence.lance_version(engine.vectors),
        outbox={
            "mode": mode,
            "changed": sorted(changed_ids) if changed_ids is not None else None,
            "partition": partition_of(kb, source_name),
        },
    )


def linked(engine: Any, source_name: str, upto: int | None) -> None:
    if source_name in engine._entities_linked_whole:
        engine._entities_linked_whole.discard(source_name)
        scope = entity_registry.linked_scope(engine.config.knowledge_base_id, source_name)
        engine.state.set_fingerprint(scope, entity_registry.REVISION, utc_now())
    if upto is None or not links_later(engine):
        return
    reconcile_outbox.complete(engine.state, engine.config.knowledge_base_id, source_name, upto)
