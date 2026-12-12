"""``search.vector_store``: where vectors live and how a query reads them.

Split out of :mod:`pheasant.config.schema` when the cloud efficiency work
added a scope-aware, quantized resident copy and object-storage locations;
``schema`` re-exports :class:`VectorStoreSettings`, so every existing import
keeps working. The rationale for each knob lives with the code that reads it
(``search/vector_resident.py``, ``search/vector_ann.py``,
``search/vector_location.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pheasant.config.model import ModelMixin

#: ``resident_dtype`` values. ``int8`` holds a quarter of the bytes and
#: re-scores its best candidates on the float32 vectors from disk.
RESIDENT_DTYPES = ("float32", "int8")


@dataclass
class VectorStoreSettings(ModelMixin):
    """Vector index backend; vectors live under ``<path>/<kb_id>/``.

    ``provider`` is ``lancedb`` (default; optional ``[vector]`` extra) or
    ``numpy`` (always available flat file). ``path`` defaults to
    ``<state>/vectors``; ``uri`` puts a LanceDB table in object storage
    instead (``az://container/prefix``), credentials from the environment.
    """

    provider: str = "lancedb"
    path: Path | None = None
    #: Object-storage location for LanceDB (az://, s3://, gs://); wins over path.
    uri: str | None = None
    #: Exact search from an in-memory copy, ~8x faster; per replica. vector_resident.py
    resident: bool = False
    #: Above this the table is not held and the disk scan answers.
    resident_max_mb: int = 1024
    #: float32 | int8: int8 holds a quarter of the bytes, re-scored on float32.
    resident_dtype: str = "float32"
    #: int8 only: candidates re-scored on full vectors, as a multiple of k.
    resident_rescore: int = 4
    #: none (exact) | ivf_hnsw_sq | ivf_pq | ivf_rq: approximate, trades recall.
    ann_index: str = "none"
    #: Rows below which no index is built (an exact scan is already ~30 ms).
    #: Also when the source_id bitmap index that serves scoped queries is built.
    ann_min_rows: int = 5_000
    #: Partitions searched per query: more is slower and closer to exact.
    ann_nprobes: int = 32
    #: HNSW candidate list size (raised to k when k is larger).
    ann_ef: int = 300
    #: IVF_PQ / IVF_RQ: re-rank k x factor candidates on full vectors.
    ann_refine_factor: int | None = 10

    def __post_init__(self) -> None:
        dtype = str(self.resident_dtype or "float32").strip().lower()
        if dtype not in RESIDENT_DTYPES:
            raise ValueError(
                f"search.vector_store.resident_dtype must be one of {RESIDENT_DTYPES}, "
                f"got {self.resident_dtype!r}"
            )
        self.resident_dtype = dtype
        if int(self.resident_rescore) < 1:
            raise ValueError("search.vector_store.resident_rescore must be at least 1")
        if self.uri is not None:
            self.uri = str(self.uri).strip() or None
