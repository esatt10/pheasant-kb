from __future__ import annotations

import logging
import threading
from typing import Any

from pheasant.persistence import cache_key, schema_check, workspace_scope

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_READY: set[tuple[int, str]] = set()

COMPLETE = {
    "fluid": {
        "builder_canvases": "layout",
        "fluid_heads": "expression",
        "fluid_operations": "id",
        "composed_storage": "kb_id",
    },
    "canvas": {
        "fluid_boards": "snapshot",
        "fluid_board_revisions": "snapshot",
        "fluid_board_operations": "request",
        "fluid_tasks": "spec_json",
        "fluid_task_promotions": "applied",
        "fluid_board_proposals": "status",
        "fluid_board_history_cursor": "redo_stack_json",
    },
    "entities": {
        "pilot_entity_revisions": "revision",
        "pilot_entity_assignments": "target_id",
        "pilot_entity_operations": "reason",
        "pilot_entity_audit": "created_at",
    },
    "evidence": {
        "fluid_evidence_receipts": "receipt_json",
        "fluid_evidence_versions": "expires_at",
        "evidence_dictionary": "value",
        "evidence_receipts_v2": "payload_bytes",
        "evidence_postings": "stage",
    },
}


def _present(conn: Any, wanted: dict[str, str]) -> bool:
    rows = conn.execute(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name IN ("
        + ",".join("?" for _ in wanted)
        + ")",
        tuple(wanted),
    ).fetchall()
    held = {(str(row[0]), str(row[1])) for row in rows}
    return set(wanted.items()) <= held


def ensure(state: Any, name: str, schema: str) -> None:
    key = (cache_key.of(state.backend), name)
    if key in _READY:
        return
    with _LOCK:
        if key in _READY:
            return
        with workspace_scope.pool(), workspace_scope.system(), state.backend.conn as conn:
            if not _present(conn, COMPLETE[name]):
                if not schema_check.managed(state):
                    raise schema_check.SchemaNotReady(
                        f"the Knowledge Builder tables ({name}) are missing"
                    )
                conn.execute("SELECT pg_advisory_xact_lock(721119860)")
                conn.executescript(schema)
        _READY.add(key)


def prepare(state: Any) -> bool:
    from pheasant.persistence import fluid, fluid_canvas, fluid_entities, fluid_evidence

    try:
        for module in (fluid, fluid_canvas, fluid_entities, fluid_evidence):
            module.initialize(state)
    except Exception:
        logger.warning(
            "Knowledge Builder tables could not be prepared; its routes will say so when used",
            exc_info=True,
        )
        return False
    return True
