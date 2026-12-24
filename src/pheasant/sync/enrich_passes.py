from __future__ import annotations

import logging
from typing import Any

from pheasant.graph import entity_registry
from pheasant.graph import okf as okf_graph
from pheasant.telemetry.sync_trace import beat, timed

logger = logging.getLogger(__name__)


def link(engine: Any, source_name: str, mode: str, changed_ids: Any) -> bool:
    complete = True

    if engine._row_working_set:
        with timed("enrich.checkpoint_seconds"):
            engine.checkpoint_graph(source_name)
        beat()
    engine.graph_builder.add_similarity_edges(
        source_name,
        changed_ids=None if mode == "full" else changed_ids,
    )
    with timed("enrich.cross_source_seconds"):
        engine.graph_builder.add_cross_source_edges()
    with timed("enrich.entities_seconds"):
        try:
            kb = engine.config.knowledge_base_id
            whole = mode == "full" or entity_registry.owes_whole(engine.state, kb, source_name)
            entity_registry.link_source(
                engine.graph_builder,
                source_name,
                artifact_ids=None if whole else sorted(changed_ids or ()),
                seeds=entity_registry.seeds_for(engine.state, kb),
                sweep=mode == "full",
            )
            if whole:
                engine._entities_linked_whole.add(source_name)
        except Exception:
            complete = False
            logger.warning("Entity registry linking failed for %s", source_name, exc_info=True)
    beat()
    with timed("enrich.okf_seconds"):
        try:
            okf_graph.apply_source(engine.graph_builder, source_name)
        except Exception:
            complete = False
            logger.warning("OKF linking failed for %s", source_name, exc_info=True)
    beat()
    with timed("enrich.memory_seconds"):
        engine._bridge_memory()
    return complete
