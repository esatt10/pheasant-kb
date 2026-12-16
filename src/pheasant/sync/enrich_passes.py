"""The graph-enrichment passes a sync runs after indexing a source.

Similarity, cross-source references, the entity registry, OKF bundles and
the memory bridge, in that order. Each pass is a measure on the sync's span
(`pheasant.sync.enrich.*_seconds`): a catalog sync on prod spent 2-4 minutes
here with no way to say where.
"""

from __future__ import annotations

import logging
from typing import Any

from pheasant.graph import entity_registry
from pheasant.graph import okf as okf_graph
from pheasant.telemetry.sync_trace import timed

logger = logging.getLogger(__name__)


def link(engine: Any, source_name: str, mode: str, changed_ids: Any) -> bool:
    """Return whether every pass succeeded so partial work stays in the outbox."""

    complete = True

    if engine._row_working_set:
        # The row-backed passes read committed path/reference catalogs.
        # Persist this batch's delta first, without advancing its manifest
        # ahead of successful enrichment.
        with timed("enrich.checkpoint_seconds"):
            engine.checkpoint_graph(source_name)  # its own share; other lanes save theirs
    engine.graph_builder.add_similarity_edges(
        source_name,
        changed_ids=None if mode == "full" else changed_ids,
    )
    with timed("enrich.cross_source_seconds"):
        engine.graph_builder.add_cross_source_edges()
    with timed("enrich.entities_seconds"):
        try:  # the entity registry (graph/entity_registry.py); fail-soft too
            kb = engine.config.knowledge_base_id
            whole = mode == "full" or entity_registry.owes_whole(engine.state, kb, source_name)
            entity_registry.link_source(
                engine.graph_builder,
                source_name,
                # A pass that owes a whole source (`reconcile.link_inputs`) reads
                # every mention; otherwise only what this commit changed, and
                # a commit that changed nothing reads none. A source this
                # revision never linked reads every mention once.
                artifact_ids=None if whole else sorted(changed_ids or ()),
                seeds=entity_registry.seeds_for(engine.state, kb),
            )
            if whole:  # recorded by reconcile.linked, once the graph is saved
                engine._entities_linked_whole.add(source_name)
        except Exception:
            complete = False
            logger.warning("Entity registry linking failed for %s", source_name, exc_info=True)
    with timed("enrich.okf_seconds"):
        try:  # OKF bundles (graph/okf.py); fail-soft, like every enrichment here
            okf_graph.apply_source(engine.graph_builder, source_name)
        except Exception:
            complete = False
            logger.warning("OKF linking failed for %s", source_name, exc_info=True)
    with timed("enrich.memory_seconds"):
        engine._bridge_memory()
    return complete
