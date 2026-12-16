"""Recover abandoned link passes on the owner of the published source.

The poller never takes a live lane or makes a connector request. It hands
one versioned intent to the writer only while the scheduler is idle. The
writer checks the publication again after acquiring the source lease.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import commit_fence
from pheasant.sync.partitions import partition_of
from pheasant.sync.queue import IndexTask

logger = logging.getLogger(__name__)


def pending(
    state: Any, kb: str, ownership: Any, *, age: float = 60, after: str = ""
) -> IndexTask | None:
    """Leave active passes alone. Check ownership again when the work runs."""
    cutoff = (datetime.now(UTC) - timedelta(seconds=age)).isoformat()
    rows = state.rows(
        "SELECT o.source_id, o.partition, o.seq, o.payload_json FROM reconcile_outbox o"
        " JOIN partition_epoch p ON p.partition=o.partition"
        " JOIN source_watermark w ON w.kb_id=o.kb_id AND w.source_id=o.source_id AND w.seq=o.seq"
        " JOIN sources s ON s.id=o.source_id AND s.enabled=1"
        " WHERE o.kb_id=? AND p.owner=? AND o.done_at IS NULL AND o.created_at<=?"
        " AND (CAST(o.payload_json AS jsonb) ->> 'manifest_sha256') IS NOT NULL"
        " AND NOT EXISTS (SELECT 1 FROM sync_runs r WHERE r.source_id=o.source_id)"
        " AND NOT EXISTS (SELECT 1 FROM removed_sources d WHERE d.source_id=o.source_id)"
        " ORDER BY CASE WHEN o.source_id>? THEN 0 ELSE 1 END, o.source_id LIMIT 32",
        (kb, ownership.owner, cutoff, after),
    )
    held = ownership.held()
    for row in rows:
        part = int(row["partition"])
        source = str(row["source_id"])
        digest = json.loads(row["payload_json"]).get("manifest_sha256")
        if not digest or part not in held or part != partition_of(kb, source):
            continue
        fence = ownership.fence(part)
        if fence is None:
            continue
        payload = {"operation": "recover_links", "seq": int(row["seq"]), "digest": digest}
        commit_fence.stamp(payload, fence, None)
        return IndexTask(id=f"links-{part}-{digest}", source_id=source, payload=payload)
    return None


def recover(engine: Any, task: IndexTask) -> Any:
    """A replay cannot advance a source or acknowledge a different publication."""
    from pheasant.sync import enrich_passes, reconcile
    from pheasant.sync.engine import SyncResult

    state, kb = engine.state, engine.config.knowledge_base_id
    source = task.source_id
    fence = commit_fence.FENCE.get()
    if fence is None or fence.partition != partition_of(kb, source):
        raise commit_fence.FencedOut("Link recovery requires the source partition")
    skipped = SyncResult(source, 0, 0, 0, 0, "skipped")
    with engine._source_write_lock(source):
        with state.conn:
            commit_fence.check(state)
        rows = reconcile.owed(engine, source)
        mark = commit_fence.watermark(state, kb, source)
        seq = task.payload["seq"]
        if not rows or not mark or rows[-1]["seq"] != seq or mark["seq"] != seq:
            return skipped
        if not state.rows("SELECT 1 FROM sources WHERE id=? AND enabled=1", (source,)):
            return skipped
        if state.source_removed(source) or state.get_fingerprint(
            commit_fence.FULL_RESUME_SCOPE.format(name=source)
        ):
            return skipped
        manifest = state.get_manifest(source)
        encoded = json.dumps(manifest, sort_keys=True, default=str).encode()
        digest = hashlib.sha256(encoded).hexdigest()
        if (
            not manifest
            or digest != task.payload["digest"]
            or rows[-1].get("manifest_sha256") != digest
        ):
            return skipped
        with engine._sync_mutex:
            engine._ensure_persisted_graph_loaded()
            mode, changed = reconcile.link_inputs("incremental", set(), rows)
            complete = enrich_passes.link(engine, source, mode, changed)
            reconcile.save_source_graph(engine, source)
            if complete:
                reconcile.linked(engine, source, seq)
            nodes, edges = engine._graph_counts()
            return SyncResult(source, 0, 0, nodes, edges, "healthy" if complete else "degraded")


def run(lanes: Any, queue: Any, worker: Any, engine: Any) -> None:
    """Keep the periodic database read off the scheduler's admission path."""
    ownership = getattr(queue, "ownership", None)
    if ownership is None:
        lanes.run()
        return
    done = threading.Event()

    def poll() -> None:
        after = ""
        while not done.wait(15):
            try:
                task = pending(
                    engine.state, engine.config.knowledge_base_id, ownership, after=after
                )
                if task is not None and lanes.offer_recovery(
                    task, lambda task=task: worker.apply_index_task(task)
                ):
                    # A failing source must give the next source a turn.
                    after = task.source_id
            except Exception:
                logger.warning("Could not schedule link recovery", exc_info=True)

    thread = threading.Thread(target=poll, name="pheasant-link-recovery", daemon=True)
    thread.start()
    try:
        lanes.run()
    finally:
        done.set()
        thread.join(timeout=5)
