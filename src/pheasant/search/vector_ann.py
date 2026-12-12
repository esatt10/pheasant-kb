"""The optional approximate index on the LanceDB vector table.

Off by default (``search.vector_store.ann_index: none``), because it trades
recall for latency and a region should choose that knowingly. Measured on the
pheasant-kb stack (60,509 x 1536-d, one core), against an exact scan's 245 ms:

==========================  ========  ===========  ===========
index, query setting        build     k=40         k=300
==========================  ========  ===========  ===========
IVF_HNSW_SQ, nprobes 32     45 s      41 ms, 0.81  54 ms, 0.68
IVF_PQ, nprobes 40 refine   385 s     32 ms, 0.70  133 ms, 0.50
==========================  ========  ===========  ===========

(latency p50, recall against the exact top-k, for short text queries). Those
vectors came from an offline hashed bag-of-words embedder, which has far less
cluster structure than a real embedding model, and recall depends on the
queries as much as the corpus: the same HNSW index kept 0.92 of the top-k for
queries drawn from the corpus itself (what ``python -m
pheasant.search.vector_ann_benchmark`` measures) against 0.68-0.81 for short
questions. Measure a region's own before turning it on, and read the
benchmark as the in-distribution case. Where the vectors fit in memory,
``search.vector_store.resident`` is exact and, on the lab, faster too: 61 ms
for the vector arm against 91 ms with this index.

``ivf_rq`` (RaBitQ, about one bit per dimension) is the smallest of the three
and is not measured here: run the benchmark on a region's own vectors first.
A scoped search filters before the top-k on any of them, through the bitmap
index on ``source_id`` that ``reconcile_scope_index`` keeps.

Re-measured on the same tier with real embeddings (14,174 x 1536-d,
``text-embedding-3-small``, LANCE_CPU_THREADS=1), against the exact scan's
98 ms, recall against the exact top-40 for off-corpus queries:

=================================  =====  =========  ======
IVF_HNSW_SQ, partitions, ef        build  k=40 p50   recall
=================================  =====  =========  ======
14 partitions (rows // 1000), 600  12 s   31.0 ms    0.995
4 partitions, 300                  15 s   16.1 ms    0.995
1 partition, 300                   18 s   12.5 ms    0.993
1 partition, 100                   18 s   10.7 ms    0.977
=================================  =====  =========  ======

Every partition is its own HNSW graph and a query walks ``nprobes`` of them,
so more partitions is more graphs to walk for no recall: LanceDB's own advice
is one partition, adding more only to bound the memory of training a graph.
Hence one per :data:`HNSW_ROWS_PER_PARTITION` rows -- one, below that -- and
``ann_ef`` 300. The 0.81 above is the hashed embedder, not the index.

The writer owns the index: :func:`reconcile` runs at the end of a sync, on the
one process that writes the table, and builds, refreshes, replaces or drops
the index to match the config. Readers only shape their query
(:func:`shape_query`), and with ``none`` they bypass any index that a previous
configuration left behind, so switching it off takes effect on the next query
rather than on the next sync.
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any

logger = logging.getLogger(__name__)

#: ``ann_index`` values and the LanceDB ``index_type`` each builds.
INDEX_TYPES = {"ivf_hnsw_sq": "IVF_HNSW_SQ", "ivf_pq": "IVF_PQ", "ivf_rq": "IVF_RQ"}
#: The scalar index that lets a scoped query (one knowledge base, one source)
#: filter before it scans: without it LanceDB's prefilter reads source_id for
#: every row, which is still exact and only slower.
SCOPE_INDEX_COLUMN = "source_id"
#: Rebuild once this share of rows arrived after the index was trained; until
#: then LanceDB scans the unindexed rows exactly and merges them in, which is
#: correct and only slower.
REFRESH_UNINDEXED_SHARE = 0.10
#: Rows per IVF_HNSW_SQ partition. A partition is one graph trained in memory
#: (~1.5 GB of float32 at 250k x 1536-d), and below this a single graph is
#: both the fastest and the most accurate shape (table above).
HNSW_ROWS_PER_PARTITION = 250_000


def configured(kind: str | None) -> str | None:
    """The normalized index kind, or None for ``none``; unknown kinds refuse."""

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
        # RaBitQ: one bit per dimension plus a correction, re-ranked on full
        # vectors like IVF_PQ. Same partition count as IVF_PQ.
        return {"index_type": "IVF_RQ", "num_partitions": max(1, round(math.sqrt(rows)))}
    if kind == "ivf_pq":
        # sqrt(rows) partitions and 16 dimensions per sub-vector: the shape
        # the table above was measured at.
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
    """Build through LanceDB's index-config API, or its older keywords.

    The keyword form (``metric=``, ``num_partitions=``) is deprecated with a
    warning on every build; the ``[vector]`` extra still allows a LanceDB
    old enough to have nothing else.
    """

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
            pass  # a create_index that predates ``config=``
    table.create_index(
        metric="cosine",
        vector_column_name="vector",
        replace=True,
        index_type=index_type,
        **options,
    )


def reconcile(table: Any, settings: Any) -> str:
    """Make the table's vector index match ``settings``; what was done.

    Maintenance, never correctness: a failure is logged and reported, and
    queries keep answering (exactly) without an index.
    """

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
            current = wanted  # LanceDB spells some types without underscores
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
    """Keep a BITMAP index on ``source_id`` once the table is big enough.

    Below ``ann_min_rows`` nothing is built, so a small region's table is the
    table it always was; above it a scoped query (a pooled knowledge base, a
    source filter) prefilters through the bitmap rather than reading the
    column. Maintenance, never correctness: a failure is logged and the
    prefilter still answers.
    """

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
        except ImportError:  # an older LanceDB: the keyword spelling it had then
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
    """One top-k query on disk: projected, and shaped by ``settings``.

    Projected because without ``select`` every hit carries its whole vector
    back into Python -- 1,536 floats a row -- to be discarded by the caller;
    ``_distance`` is named because LanceDB has announced it stops adding it
    unasked. A LanceDB too old for either (the ``[vector]`` extra allows 0.6)
    gets the unprojected query this always ran, which with no index is the
    same answer.
    """

    vector = [float(value) for value in query_vec]
    try:
        query = table.search(vector).distance_type("cosine").limit(k)
        if where:
            # prefilter: the top k *of the scope*, not the top k of the
            # table filtered afterwards (which loses a small scope's rows).
            query = query.where(where, prefilter=True)
        query = query.select(["chunk_id", "payload_json", "_distance"])
        return shape_query(query, settings, k).to_list()
    except (AttributeError, TypeError, ValueError):
        query = table.search(vector).distance_type("cosine").limit(k)
        if where:
            query = query.where(where, prefilter=True)
        return query.to_list()


def shape_query(query: Any, settings: Any, k: int) -> Any:
    """Apply the configured query-time knobs to one LanceDB vector query."""

    kind = configured(getattr(settings, "ann_index", "none"))
    if kind is None:
        return query.bypass_vector_index()
    query = query.nprobes(int(getattr(settings, "ann_nprobes", 32) or 32))
    if kind == "ivf_hnsw_sq":
        return query.ef(max(int(getattr(settings, "ann_ef", 300) or 300), k))
    refine = getattr(settings, "ann_refine_factor", None)
    return query.refine_factor(int(refine)) if refine else query
