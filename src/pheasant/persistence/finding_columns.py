from __future__ import annotations

from typing import Any

RULE = "agent-finding-v1"
COLUMNS = {
    "kb_id": "TEXT",
    "agent": "TEXT",
    "session": "TEXT",
    "reason": "TEXT",
    "state_reason": "TEXT",
    "version": "INTEGER NOT NULL DEFAULT 1",
    "last_used_at": "TEXT",
    "job_id": "TEXT",
}


def migrate(store: Any) -> None:
    present = set(store.backend.table_columns("memory_candidates"))
    if not present:
        return
    missing = [name for name in COLUMNS if name not in present]
    for name in missing:
        store.conn.execute(
            f"ALTER TABLE memory_candidates ADD COLUMN IF NOT EXISTS {name} {COLUMNS[name]}"
        )
    if missing:
        store.conn.commit()
