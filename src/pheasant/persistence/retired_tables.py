from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import cache_key

QUOTED_TABLES = (
    "question_routes",
    "question_companions",
    "question_companion_progress",
    "question_companion_conflicts",
    "question_companion_lineages",
)
EXPIRING_TABLE = "fluid_evidence_versions"
_PRESENT: dict[Any, frozenset[str]] = {}


def present(state: Any) -> frozenset[str]:
    key = cache_key.of(state.backend)
    if key not in _PRESENT:
        rows = state.conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_name = ANY(?)",
            ([*QUOTED_TABLES, EXPIRING_TABLE],),
        ).fetchall()
        _PRESENT[key] = frozenset(str(row[0]) for row in rows)
    return _PRESENT[key]


def forget_documents(state: Any, artifact_ids: list[str]) -> None:
    held = present(state)
    for table in QUOTED_TABLES:
        if artifact_ids and table in held:
            state.conn.execute(
                f"DELETE FROM {table} WHERE artifact_id = ANY(?)", (list(artifact_ids),)
            )


def forget_source(state: Any, source_id: str) -> None:
    held = present(state)
    for table in QUOTED_TABLES:
        if table in held:
            state.conn.execute(
                f"DELETE FROM {table} WHERE artifact_id IN "
                "(SELECT id FROM artifacts WHERE source_id=?)",
                (source_id,),
            )


def forget_expired(state: Any) -> None:
    with state.conn:
        if EXPIRING_TABLE in present(state):
            state.conn.execute(
                f"DELETE FROM {EXPIRING_TABLE} WHERE expires_at IS NULL OR expires_at <= ?",
                (datetime.now(UTC).isoformat(),),
            )
