from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import size_limit
from pheasant.services import ServiceContext

logger = logging.getLogger(__name__)

NATIVE_DIMENSIONS = {
    "text-embedding-3-small": 1536,
    "text-embedding-3-large": 3072,
    "text-embedding-ada-002": 1536,
}
STUB_DIMENSIONS = 64
FLOAT32_BYTES = 4
CONTENT_TABLES = ("chunks", "chunks_fts", "artifacts", "graph_nodes", "graph_edges")
REUSE_WINDOW_DAYS = 30


def dimensions(config: Any) -> int | None:
    settings = config.search.embeddings
    if not settings.enabled:
        return None
    if settings.dimensions:
        return int(settings.dimensions)
    if str(settings.provider).lower() == "stub":
        return STUB_DIMENSIONS
    return NATIVE_DIMENSIONS.get(str(settings.model), 1536)


def _chunks(context: ServiceContext, key: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in context.state.rows(
        "SELECT s.knowledge_base_id AS kb, COUNT(c.id) AS chunks FROM chunks c "
        "JOIN sources s ON s.id=c.source_id GROUP BY s.knowledge_base_id"
    ):
        kb = key(row["kb"])
        out[kb] = out.get(kb, 0) + int(row["chunks"] or 0)
    return out


def _content_bytes(context: ServiceContext) -> int | None:
    try:
        rows = context.state.rows(
            "SELECT COALESCE(SUM(pg_total_relation_size(c.oid)), 0) AS bytes FROM pg_class c "
            "WHERE c.relkind='r' AND c.relname IN ("
            + ",".join("?" for _ in CONTENT_TABLES)
            + ") AND pg_table_is_visible(c.oid)",
            CONTENT_TABLES,
        )
        return int(rows[0]["bytes"] or 0) if rows else None
    except Exception:  # noqa: BLE001 - a figure, never a failure
        logger.debug("content table sizes unavailable", exc_info=True)
        return None


def _reused(context: ServiceContext, key: Any) -> dict[str, int]:
    since = (datetime.now(UTC) - timedelta(days=REUSE_WINDOW_DAYS)).isoformat()
    out: dict[str, int] = {}
    try:
        rows = context.state.rows(
            "SELECT s.knowledge_base_id AS kb, e.details_json FROM sync_events e "
            "JOIN sources s ON s.id=e.source_id "
            "WHERE e.finished_at >= ? AND e.details_json LIKE ?",
            (since, '%"reused_vectors"%'),
        )
    except Exception:  # noqa: BLE001
        return out
    for row in rows:
        try:
            count = int(json.loads(row["details_json"] or "{}").get("reused_vectors") or 0)
        except (TypeError, ValueError):
            continue
        kb = key(row["kb"])
        out[kb] = out.get(kb, 0) + count
    return out


def _history(context: ServiceContext, key: Any) -> dict[str, dict[str, int]]:
    from pheasant.persistence import document_history

    out: dict[str, dict[str, int]] = {}
    try:
        held = document_history.usage(context.state)
        owners = context.state.rows("SELECT id, knowledge_base_id AS kb FROM sources")
    except Exception:  # noqa: BLE001 - a figure, never a failure
        logger.debug("history sizes unavailable", exc_info=True)
        return out
    for row in owners:
        used = held.get(str(row["id"]))
        if used is not None:
            total = out.setdefault(key(row["kb"]), {"versions": 0, "bytes": 0})
            total["versions"] += used["versions"]
            total["bytes"] += used["bytes"]
    return out


def per_knowledge_base(context: ServiceContext, key: Any) -> dict[str, dict[str, Any]]:
    config = context.config
    try:
        chunks = _chunks(context, key)
    except Exception:  # noqa: BLE001 - the overview still lists, without these
        logger.warning("per-kb chunk counts unavailable", exc_info=True)
        return {}
    total_chunks = sum(chunks.values())
    content = _content_bytes(context)
    reused = _reused(context, key)
    dims = dimensions(config)
    store = config.search.vector_store
    per_dim = 1 if getattr(store, "resident_dtype", "float32") == "int8" else FLOAT32_BYTES
    pooled_limit = size_limit.pooled_limit_gb(config)
    out: dict[str, dict[str, Any]] = {}
    for kb, count in chunks.items():
        out[kb] = {
            "chunks": count,
            "vector_bytes": {
                "disk": count * dims * FLOAT32_BYTES if dims else 0,
                "resident": count * dims * per_dim if dims and store.resident else 0,
                "dimensions": dims,
            },
            "postgres_bytes": {
                "estimate": round(content * count / total_chunks)
                if content is not None and total_chunks
                else None,
                "basis": "content tables shared out by chunk count",
            },
            "reused_embeddings_30d": reused.get(kb, 0),
        }
    for kb in reused:
        out.setdefault(
            kb,
            {
                "chunks": 0,
                "vector_bytes": {"disk": 0, "resident": 0, "dimensions": dims},
                "postgres_bytes": {"estimate": 0, "basis": "no chunks"},
                "reused_embeddings_30d": reused[kb],
            },
        )
    for kb, used in _history(context, key).items():
        if kb in out:
            out[kb]["history"] = used
    if pooled_limit is not None:
        for entry in out.values():
            entry["limit_gb"] = pooled_limit
    return out


def attach(context: ServiceContext, entries: list[dict[str, Any]], key: Any) -> dict[str, Any]:
    measures = per_knowledge_base(context, key)
    configured = context.config.knowledge_base_id
    pooled_limit = size_limit.pooled_limit_gb(context.config)
    totals = {"chunks": 0, "vector_disk_bytes": 0, "vector_resident_bytes": 0}
    for entry in entries:
        storage = measures.get(entry["id"])
        if storage is None:
            storage = {
                "chunks": 0,
                "vector_bytes": {"disk": 0, "resident": 0, "dimensions": None},
                "postgres_bytes": {"estimate": None, "basis": "not measured"},
                "reused_embeddings_30d": 0,
            }
        if pooled_limit is not None and entry["id"] != configured:
            storage["limit_gb"] = pooled_limit
            storage["limit_used"] = round(
                entry.get("bytes", 0) / (pooled_limit * size_limit.BYTES_PER_GB), 4
            )
        else:
            storage.pop("limit_gb", None)
        entry["storage"] = storage
        totals["chunks"] += storage["chunks"]
        totals["vector_disk_bytes"] += storage["vector_bytes"]["disk"]
        totals["vector_resident_bytes"] += storage["vector_bytes"]["resident"]
    totals["postgres_content_bytes"] = _content_bytes(context)
    return totals
