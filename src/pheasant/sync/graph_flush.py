"""A large graph delta reaches the store in short transactions.

One writer runs several sources' syncs at once (`sync/lanes.py`), and every
commit takes the engine's mutex and, in the database, the knowledge base's
graph write lock (`persistence/graph_rows.py`). A full sync used to write its
whole delta in one of each: the clear's removal of every node it held, and
then every node and edge it rebuilt. On the hosted region that held both for
minutes, and a one-file edit to another source waited 124 s for it to end.

So a source's share of the delta past `BATCH` keys is written a batch at a
time, each batch captured, written and cleared under the mutex, with the
mutex released between batches so another source's commit goes in between.
A batch is never captured under one hold and cleared under another: a commit
landing in between could re-dirty a key the clear would then forget.

Nothing about atomicity is given up that a reader relied on. A full sync's
source is already partial while it runs (its chunks are cleared first), and
a source's watermark moves only when its sync finishes
(`persistence/commit_fence.py`), so "searchable" still waits for all of it.
"""

from __future__ import annotations

import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

#: A pause after each batch. A lock is not fair: a thread that releases one
#: and takes it again at once nearly always wins, so a waiting commit got in
#: only now and then -- 48 s for an edit beside a full sync's flush on the
#: hosted region. A few milliseconds hand the lock to whoever is waiting.
YIELD_SECONDS = 0.005

#: Keys (nodes, removals, endpoint pairs) a batch takes, a few rows each
#: and a few round trips: 2,000 measured 2-3 s locally, so well under a second.
BATCH = 500


def flush_source(engine: Any, source_name: str, *, batch: int | None = None) -> int:
    """Write ``source_name``'s delta down to under one batch; batches written.

    Call it without the mutex held, or it is never released between batches.
    What is left is written by the caller's own save, with its manifest.
    """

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
    # The node search index too: past `_INDEX_REBUILD_THRESHOLD` pending, a
    # flush rebuilt the whole knowledge base's index from every node, which
    # held the mutex 137 s after a full sync on the hosted region.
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
    """A full sync's clear: the source's rows go, a batch at a time.

    ``resume_scope`` reads ``starting`` until the last batch is written, so a
    writer that dies partway runs the full sync again from its clear.

    The text and chunk rows are one indexed delete by source and touch no
    other source's rows, so they need no mutex. The graph removal is taken
    in batches of node ids, each removed and written under one mutex hold.
    """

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
    if by_source is not None:  # the row working set reads its source index
        return [*by_source(source_name), source_node]
    with builder.graph.reading():
        return [
            node_id
            for node_id, attrs in builder.graph.iter_nodes()
            if attrs.get("source_id") == source_name or node_id == source_node
        ]
