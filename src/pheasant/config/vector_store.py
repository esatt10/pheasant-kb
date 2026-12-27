from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pheasant.config.model import ModelMixin

RESIDENT_DTYPES = ("float32", "int8")


@dataclass
class VectorStoreSettings(ModelMixin):
    provider: str = "lancedb"
    path: Path | None = None
    uri: str | None = None
    resident: bool = False
    resident_max_mb: int = 1024
    resident_dtype: str = "float32"
    resident_rescore: int = 4
    ann_index: str = "none"
    ann_min_rows: int = 5_000
    ann_nprobes: int = 32
    ann_ef: int = 300
    ann_refine_factor: int | None = 10
    side_by_side: bool = True
    keep_previous_hours: float = 72.0

    def __post_init__(self) -> None:
        if float(self.keep_previous_hours) < 0:
            raise ValueError("search.vector_store.keep_previous_hours cannot be negative")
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
