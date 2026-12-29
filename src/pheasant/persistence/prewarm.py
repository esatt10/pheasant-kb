from __future__ import annotations

import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

SEARCH_RELATIONS: tuple[str, ...] = (
    "chunks_fts",
    "chunks",
    "graph_nodes_fts",
    "graph_nodes",
    "artifacts",
    "graph_edges",
)

MAX_BYTES = 1536 * 1024 * 1024

CACHE_SHARE = 0.6

MARKER = "pheasant-prewarm"


def warm_search_relations(
    state: Any,
    *,
    relations: tuple[str, ...] = SEARCH_RELATIONS,
    max_bytes: int = MAX_BYTES,
) -> dict[str, Any]:
    began = time.monotonic()
    try:
        if not _extension(state):
            logger.warning(
                "The search index is not loaded into memory at start, so first searches read "
                "from disk. An owner of this database fixes it by running once: "
                "CREATE EXTENSION pg_prewarm"
            )
            return {"available": False, "reason": "pg_prewarm is not installed on this server"}
        targets = _targets(state, relations)
        shared = int(
            state.rows("SELECT pg_size_bytes(current_setting('shared_buffers')) AS b")[0]["b"]
        )
    except Exception as exc:  # noqa: BLE001 - a warm-up must never fail a boot
        logger.debug("prewarm: could not plan", exc_info=True)
        return {"available": False, "reason": str(exc)}
    chosen: list[tuple[str, int]] = []
    skipped: list[str] = []
    total = 0
    for name, size in targets:
        if size <= 0:
            continue
        if total + size > max_bytes:
            skipped.append(name)
            continue
        chosen.append((name, size))
        total += size
    blocks = held = 0
    room = int(shared * CACHE_SHARE)
    failed: list[str] = []
    for name, size in chosen:
        mode = "buffer" if held + size <= room else "read"
        try:
            row = state.rows(
                f"SELECT /* {MARKER} */ pg_prewarm(CAST(? AS regclass), ?) AS blocks",
                (name, mode),
            )
            blocks += int(row[0]["blocks"] or 0)
            held += size if mode == "buffer" else 0
        except Exception:  # noqa: BLE001 - one relation (dropped mid-way, say) is not all
            logger.debug("prewarm: %s failed", name, exc_info=True)
            failed.append(name)
    outcome = {
        "available": True,
        "mode": "buffer" if held == total else "read",
        "buffered_bytes": held,
        "relations": len(chosen) - len(failed),
        "bytes": total,
        "blocks": blocks,
        "skipped": skipped,
        "failed": failed,
        "seconds": round(time.monotonic() - began, 2),
    }
    logger.info(
        "Warmed the search path's tables: %d relation(s), %.0f MB read, %.0f MB of it into "
        "the database's own cache, in %.1fs",
        outcome["relations"],
        total / 1048576,
        held / 1048576,
        outcome["seconds"],
    )
    return outcome


def install(store: Any) -> None:
    try:
        with store.conn:
            store.conn.execute("CREATE EXTENSION IF NOT EXISTS pg_prewarm")
    except Exception:  # noqa: BLE001 - searches work without it, only colder
        logger.warning("pg_prewarm could not be installed", exc_info=True)


def _extension(state: Any) -> bool:
    if state.rows("SELECT 1 AS ok FROM pg_extension WHERE extname = 'pg_prewarm'"):
        return True
    if not state.rows("SELECT 1 AS ok FROM pg_available_extensions WHERE name = 'pg_prewarm'"):
        return False
    try:
        state.execute("CREATE EXTENSION IF NOT EXISTS pg_prewarm")
    except Exception:  # noqa: BLE001 - not allowed to (not a superuser): skip
        logger.debug("prewarm: cannot create the pg_prewarm extension", exc_info=True)
        return False
    return True


def _targets(state: Any, relations: tuple[str, ...]) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for relation in relations:
        rows = state.rows(
            "WITH parts AS (SELECT to_regclass(?)::oid AS oid"
            " UNION SELECT relid::oid FROM pg_partition_tree(to_regclass(?)))"
            " SELECT c.oid::regclass::text AS name, pg_relation_size(c.oid) AS size, 1 AS ord"
            " FROM pg_class c JOIN parts p ON p.oid = c.oid"
            " UNION ALL"
            " SELECT i.oid::regclass::text, pg_relation_size(i.oid),"
            " CASE WHEN a.amname = 'bm25' THEN 0 ELSE 2 END"
            " FROM pg_index x JOIN parts p ON p.oid = x.indrelid"
            " JOIN pg_class i ON i.oid = x.indexrelid JOIN pg_am a ON a.oid = i.relam"
            " ORDER BY ord, name",
            (relation, relation),
        )
        out.extend((str(row["name"]), int(row["size"] or 0)) for row in rows)
    return out
