from __future__ import annotations

from collections.abc import Callable
from typing import Any

ROWS = 1_000

OnBatch = Callable[[], None]


def insert(conn: Any, statement: str, rows: list[Any], on_batch: OnBatch | None) -> None:
    for start in range(0, len(rows), ROWS):
        conn.executemany(statement, rows[start : start + ROWS])
        if on_batch is not None:
            on_batch()
