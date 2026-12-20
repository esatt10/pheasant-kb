from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from pheasant.ingestion.pipeline import utc_now
from pheasant.persistence.graph_store import SNAPSHOT_PATTERN

logger = logging.getLogger(__name__)


def restore_iso_ts(filename_ts: str) -> str:
    ts = filename_ts.rstrip("Z")
    if "T" in ts:
        date_part, _, time_part = ts.partition("T")
        return f"{date_part}T{time_part.replace('-', ':')}"
    return ts


def snapshot_after_sync(engine: Any) -> None:
    storage = engine.config.storage
    if not storage.graph_snapshots:
        return
    if getattr(engine, "_row_working_set", False) and storage.graph_snapshot_interval_seconds > 0:
        from pheasant.sync.history_publisher import request

        request(engine)
        return
    kb_id = engine.config.knowledge_base_id
    try:
        now = utc_now()
        if snapshot_due(engine.graph_store, kb_id, now, storage.graph_snapshot_interval_seconds):
            resident = (
                engine.graph_builder.graph
                if engine._loads_persisted_graph and engine._graph_loaded
                else None
            )
            engine.graph_store.snapshot_current(kb_id, now, resident=resident)
        max_bytes = int(float(storage.max_state_size_gb) * 1024**3)
        engine.graph_store.enforce_retention(kb_id, max_bytes)
    except Exception as exc:  # noqa: BLE001 - snapshots must not fail sync
        logger.warning("Graph snapshot/retention failed for %s: %s", kb_id, exc)


def snapshot_due(graph_store: Any, kb_id: str, now: str, interval_seconds: int) -> bool:
    if interval_seconds <= 0:
        return True
    snapshots = graph_store.list_snapshots(kb_id)
    if not snapshots:
        return True
    match = SNAPSHOT_PATTERN.match(snapshots[-1].name)
    if not match:
        return True
    iso = restore_iso_ts(match.group("ts"))
    try:
        last = datetime.fromisoformat(iso)
        current = datetime.fromisoformat(now.rstrip("Z"))
    except ValueError:
        return True
    return (current - last).total_seconds() >= interval_seconds
