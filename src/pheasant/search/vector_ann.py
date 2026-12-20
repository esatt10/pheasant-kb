from __future__ import annotations

import logging
import math
import time
from typing import Any

logger = logging.getLogger(__name__)

INDEX_TYPES = {"ivf_hnsw_sq": "IVF_HNSW_SQ", "ivf_pq": "IVF_PQ", "ivf_rq": "IVF_RQ"}
SCOPE_INDEX_COLUMN = "source_id"
REFRESH_UNINDEXED_SHARE = 0.10
HNSW_ROWS_PER_PARTITION = 250_000


def configured(kind: str | None) -> str | None:
    name = (kind or "none").strip().lower()
    if name in {"", "none", "off"}:
        return None
    if name not in INDEX_TYPES:
        raise ValueError(
            f"Unsupported search.vector_store.ann_index {kind!r}; "
            f"expected 'none' or one of {sorted(INDEX_TYPES)}"
        )
    return name


def _vector_index(table: Any) -> Any | None:
    for index in table.list_indices():
        if "vector" in list(getattr(index, "columns", []) or []):
            return index
    return None


def _build_options(kind: str, rows: int, width: int) -> dict[str, Any]:
    if kind == "ivf_rq":
        return {"index_type": "IVF_RQ", "num_partitions": max(1, round(math.sqrt(rows)))}
    if kind == "ivf_pq":
        return {
            "index_type": "IVF_PQ",
            "num_partitions": max(1, round(math.sqrt(rows))),
            "num_sub_vectors": max(1, width // 16),
        }
    return {
        "index_type": "IVF_HNSW_SQ",
        "num_partitions": max(1, math.ceil(rows / HNSW_ROWS_PER_PARTITION)),
    }


def _create(table: Any, options: dict[str, Any]) -> None:
    options = dict(options)
    index_type = options.pop("index_type")
    try:
        import lancedb.index as lance_index

        config_type = {
            "IVF_HNSW_SQ": lance_index.HnswSq,
            "IVF_PQ": lance_index.IvfPq,
            "IVF_RQ": getattr(lance_index, "IvfRq", None),
        }[index_type]
        if config_type is None:
            raise ImportError(f"{index_type} needs a newer LanceDB")
        config = config_type(distance_type="cosine", **options)
    except (ImportError, TypeError):
        config = None
    if config is not None:
        try:
            table.create_index("vector", replace=True, config=config)
            return
        except TypeError:
            pass
    table.create_index(
        metric="cosine",
        vector_column_name="vector",
        replace=True,
        index_type=index_type,
        **options,
    )


def reconcile(table: Any, settings: Any) -> str:
    kind = configured(getattr(settings, "ann_index", "none"))
    reconcile_scope_index(table, settings)
    try:
        existing = _vector_index(table)
        if kind is None:
            if existing is None:
                return "none"
            table.drop_index(existing.name)
            logger.info("Dropped the vector index %s (ann_index: none)", existing.name)
            return "dropped"
        rows = int(table.count_rows())
        if rows < int(getattr(settings, "ann_min_rows", 0) or 0):
            return "below_min_rows"
        wanted = INDEX_TYPES[kind]
        current = str(getattr(existing, "index_type", "") or "").upper() if existing else None
        if existing is not None and current == wanted.replace("_", ""):
            current = wanted
        if existing is not None and current == wanted:
            stats = table.index_stats(existing.name)
            unindexed = int(getattr(stats, "num_unindexed_rows", 0) or 0)
            if unindexed <= REFRESH_UNINDEXED_SHARE * max(1, rows):
                return "current"
        width = int(getattr(table.schema.field("vector").type, "list_size", 0) or 0)
        started = time.monotonic()
        _create(table, _build_options(kind, rows, width))
        logger.info(
            "Built the %s vector index over %d rows in %.1fs",
            wanted,
            rows,
            time.monotonic() - started,
        )
        return "built"
    except Exception:  # noqa: BLE001 - an index is an optimisation
        logger.warning("Vector index maintenance failed; searching exactly", exc_info=True)
        return "failed"


def reconcile_scope_index(table: Any, settings: Any) -> str:
    try:
        rows = int(table.count_rows())
        if rows < int(getattr(settings, "ann_min_rows", 0) or 0):
            return "below_min_rows"
        for index in table.list_indices():
            if list(getattr(index, "columns", []) or []) == [SCOPE_INDEX_COLUMN]:
                stats = table.index_stats(index.name)
                unindexed = int(getattr(stats, "num_unindexed_rows", 0) or 0)
                if unindexed <= REFRESH_UNINDEXED_SHARE * max(1, rows):
                    return "current"
        try:
            from lancedb.index import Bitmap
        except ImportError:
            table.create_scalar_index(SCOPE_INDEX_COLUMN, index_type="BITMAP", replace=True)
        else:
            table.create_index(SCOPE_INDEX_COLUMN, config=Bitmap(), replace=True)
        return "built"
    except Exception:  # noqa: BLE001 - an index is an optimisation
        logger.warning("Vector scope index maintenance failed; filtering by scan", exc_info=True)
        return "failed"


def query_table(
    table: Any, query_vec: list[float], k: int, settings: Any, where: str | None = None
) -> list[dict]:
    vector = [float(value) for value in query_vec]
    try:
        query = table.search(vector).distance_type("cosine").limit(k)
        if where:
            query = query.where(where, prefilter=True)
        query = query.select(["chunk_id", "payload_json", "_distance"])
        return shape_query(query, settings, k).to_list()
    except (AttributeError, TypeError, ValueError):
        query = table.search(vector).distance_type("cosine").limit(k)
        if where:
            query = query.where(where, prefilter=True)
        return query.to_list()


def shape_query(query: Any, settings: Any, k: int) -> Any:
    kind = configured(getattr(settings, "ann_index", "none"))
    if kind is None:
        return query.bypass_vector_index()
    query = query.nprobes(int(getattr(settings, "ann_nprobes", 32) or 32))
    if kind == "ivf_hnsw_sq":
        return query.ef(max(int(getattr(settings, "ann_ef", 300) or 300), k))
    refine = getattr(settings, "ann_refine_factor", None)
    return query.refine_factor(int(refine)) if refine else query
