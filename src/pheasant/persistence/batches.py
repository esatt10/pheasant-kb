from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

ROWS = 1_000

CHUNK_INTEGERS = (
    "chunk_index",
    "start_line",
    "end_line",
    "token_estimate",
    "page_start",
    "page_end",
)
CHUNK_COLUMNS = (
    *("id", "artifact_id", "source_id", "heading_path", "text", "text_hash", "summary"),
    *CHUNK_INTEGERS,
)
TERM_COLUMNS = (
    *("id", "artifact_id", "source_id", "node_id", "node_type", "term", "normalized_term"),
    *("weight", "metadata_json"),
)
SYMBOL_COLUMNS = (
    *("id", "artifact_id", "source_id", "language", "symbol_type", "name", "qualified_name"),
    *("start_line", "end_line", "signature", "docstring_summary"),
)

OnBatch = Callable[[], None]


def bulk(
    conn: Any,
    table: str,
    columns: Sequence[str],
    rows: Iterable[Sequence[Any]],
    *,
    types: Mapping[str, str] | None = None,
    constants: Mapping[str, tuple[str, tuple[Any, ...]]] | None = None,
    conflict: str = "",
    on_batch: OnBatch | None = None,
    size: int = ROWS,
) -> int:
    held = rows if isinstance(rows, list) else list(rows)
    types, constants = types or {}, constants or {}
    arrays = ",".join(f"?::{types.get(column, 'text')}[]" for column in columns)
    fixed = "".join(f",(SELECT {expression})" for expression, _ in constants.values())
    bound = tuple(value for _, values in constants.values() for value in values)
    statement = (
        f"INSERT INTO {table}({','.join((*columns, *constants))}) "
        f"SELECT {','.join(f'fresh.{column}' for column in columns)}{fixed} "
        f"FROM unnest({arrays}) AS fresh({','.join(columns)}) {conflict}"
    )
    for start in range(0, len(held), size):
        part = held[start : start + size]
        conn.execute(statement, (*bound, *(list(values) for values in zip(*part, strict=True))))
        if on_batch is not None:
            on_batch()
    return len(held)
