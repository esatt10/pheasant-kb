"""Searchable first, linked after: the engine's half of the reconcile outbox.

With the work queue on, a source's commit is made visible -- watermark moved,
token satisfied -- as soon as its own rows, chunks and vectors are in, and the
enrichment passes (`sync/enrich_passes.py`) run after it, still inside the
same task and the same writer. What the commit owes them meanwhile is a row of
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


def link_mode(mode: str, owed_rows: list[dict[str, Any]], deferred: bool = False) -> str:
    """A pass owed by an earlier commit links the whole source: the changes
    that commit made are not this pass's to know. So does one a deferred
    sync left owing (its dirty fingerprint), for the same reason."""

    if mode == "full" or deferred or any(row.get("changed") is None for row in owed_rows):
        return "full"
    return mode


def save_source_graph(engine: Any, source_name: str) -> None:
    engine.flush_node_index(source_name)
    engine.graph_store.save(
        engine.config.knowledge_base_id, engine.graph_builder.graph, source_name
    )
    engine._graph_dirty = engine.graph_builder.graph.owes_graph_delta()
    engine._last_checkpoint = time.monotonic()


def make_visible(
    engine: Any, source_name: str, manifest: dict[str, Any], mode: str, changed_ids: Any
) -> None:
    """Commit the source's own rows and move its watermark, owing its links."""

    kb = engine.config.knowledge_base_id
    save_source_graph(engine, source_name)
    commit_fence.finish_source(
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


def linked(engine: Any, source_name: str, owed_rows: list[dict[str, Any]]) -> None:
    """The passes for ``source_name`` have run and saved: close what was owed.

    Up to this commit's sequence, or everything when it also linked what an
    earlier commit owed (its rows are stale inputs now: a no-op)."""

    if source_name in engine._entities_linked_whole:
        engine._entities_linked_whole.discard(source_name)
        scope = entity_registry.linked_scope(engine.config.knowledge_base_id, source_name)
        engine.state.set_fingerprint(scope, entity_registry.REVISION, utc_now())
    if not links_later(engine):
        return
    mark = commit_fence.MARK.get()
    upto = mark.seq if mark is not None and not owed_rows else None
    reconcile_outbox.complete(engine.state, engine.config.knowledge_base_id, source_name, upto)
