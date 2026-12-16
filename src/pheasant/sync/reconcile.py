"""Searchable first, linked after: the engine's half of the reconcile outbox.

With the work queue on, a source's commit is made visible -- watermark moved,
token satisfied -- as soon as its own rows, chunks and vectors are in, and the
enrichment passes (`sync/enrich_passes.py`) run after it, optionally in a
separate writer process. What the commit owes them meanwhile is a row of
`persistence/reconcile_outbox.py`, written in the commit's own transaction and
closed once the passes have saved. Without the queue nothing here runs: a
standalone region links first and publishes once, exactly as before.
"""

from __future__ import annotations

import time
from typing import Any

from pheasant.graph import entity_registry
from pheasant.ingestion.pipeline import utc_now
from pheasant.persistence import commit_fence, reconcile_outbox
from pheasant.sync.partitions import partition_of


def links_later(engine: Any) -> bool:
    """Whether commits become searchable before their links are drawn."""

    return bool(engine.config.sync.queue.enabled)


def independent(engine: Any) -> bool:
    """Only offload actual stream deliveries with a partition owner and row graph."""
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
    """Whether the entity registry has never linked ``source_name`` whole.

    Such a source links on its next sync even when nothing changed: a GTM
    catalog with nothing new to publish otherwise stayed unlinked, its names
    unknown to every entity card, until a full sync re-researched it."""

    return entity_registry.owes_whole(engine.state, kb_id, source_name)


def link_inputs(
    mode: str, changed: set[str], owed_rows: list[dict[str, Any]], deferred: bool = False
) -> tuple[str, set[str]]:
    """Cover every publication we will acknowledge, including a failed prior pass."""
    if mode == "full" or deferred:
        return "full", changed
    inputs = changed.copy()
    for row in owed_rows:
        if row.get("mode") == "full" or not row.get("changed"):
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
        # Never populate the search cache from a rejected graph delta.
        engine.flush_node_index(source_name)
    engine._graph_dirty = engine.graph_builder.graph.owes_graph_delta()
    engine._last_checkpoint = time.monotonic()


def make_visible(
    engine: Any, source_name: str, manifest: dict[str, Any], mode: str, changed_ids: Any
) -> int | None:
    """Commit the source's own rows and move its watermark, owing its links."""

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
            "changed": sorted(changed_ids) if changed_ids else None,
            "partition": partition_of(kb, source_name),
        },
    )


def linked(engine: Any, source_name: str, upto: int | None) -> None:
    """The passes for ``source_name`` have run and saved: close what was owed.

    A whole-source pass still covers only the cut observed before linking."""

    if source_name in engine._entities_linked_whole:
        engine._entities_linked_whole.discard(source_name)
        scope = entity_registry.linked_scope(engine.config.knowledge_base_id, source_name)
        engine.state.set_fingerprint(scope, entity_registry.REVISION, utc_now())
    if upto is None or not links_later(engine):
        return
    reconcile_outbox.complete(engine.state, engine.config.knowledge_base_id, source_name, upto)
