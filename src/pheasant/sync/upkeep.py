from __future__ import annotations

from typing import Any

from pheasant.search.node_index import reconcile


def _verified(engine: Any, kind: str) -> set[str]:
    held = engine.__dict__.setdefault("_upkeep_verified", {})
    return held.setdefault(kind, set())


def _row_counts(engine: Any, source_name: str) -> tuple[int, int]:
    row = engine.state.rows(
        "SELECT (SELECT COUNT(*) FROM graph_nodes WHERE kb_id=? AND source_id=?) AS saved, "
        "(SELECT COUNT(*) FROM graph_nodes_fts WHERE source_id=?) AS searchable",
        (engine.config.knowledge_base_id, source_name, source_name),
    )[0]
    return int(row["saved"]), int(row["searchable"])


def reconcile_nodes(engine: Any, source_name: str, *, missing: bool = False) -> None:
    verified = _verified(engine, "nodes")
    if not missing and source_name in verified:
        saved, searchable = _row_counts(engine, source_name)
        if saved == searchable:
            return

    def working() -> Any:
        with engine._sync_mutex:
            engine._ensure_persisted_graph_loaded()
            return engine.graph_builder.graph

    reconcile(
        engine.node_index,
        source_name,
        kb_id=engine.config.knowledge_base_id,
        graph=working,
        saved_rows=True,
        missing=missing,
    )
    verified.add(source_name)


def prune_vectors(engine: Any, source_name: str, *, changed: bool) -> int:
    verified = _verified(engine, "vectors")
    if not changed and source_name in verified:
        return 0
    live = {
        str(row["id"])
        for row in engine.state.rows("SELECT id FROM chunks WHERE source_id=?", (source_name,))
    }
    from pheasant.sync.pack_switch import later

    pruned = later(engine, lambda: engine.vectors.prune_source(source_name, live))
    verified.add(source_name)
    return pruned or 0
