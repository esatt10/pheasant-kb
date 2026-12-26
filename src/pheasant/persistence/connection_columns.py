from __future__ import annotations

from typing import Any

COLUMNS = {
    "record_id": "TEXT",
    "refresh_owner": "TEXT",
    "refresh_until": "DOUBLE PRECISION",
    "refresh_state": "TEXT",
}


def migrate(store: Any) -> None:
    present = set(store.backend.table_columns("connections"))
    if not present:
        return
    missing = [name for name in COLUMNS if name not in present]
    for name in missing:
        store.conn.execute(
            f"ALTER TABLE connections ADD COLUMN IF NOT EXISTS {name} {COLUMNS[name]}"
        )
    if missing:
        store.conn.commit()
