from __future__ import annotations

import threading
from typing import Any

from pheasant.persistence import cache_key, workspace_scope

SCHEMA = """
CREATE TABLE IF NOT EXISTS pilot_entity_revisions (
 kb_id TEXT PRIMARY KEY, revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS pilot_entity_assignments (
 kb_id TEXT NOT NULL, mention_id TEXT NOT NULL, target_id TEXT NOT NULL,
 PRIMARY KEY(kb_id,mention_id)
);
CREATE TABLE IF NOT EXISTS pilot_entity_operations (
 operation_id TEXT PRIMARY KEY, kb_id TEXT NOT NULL, actor TEXT NOT NULL,
 idempotency_key TEXT NOT NULL, request_json TEXT NOT NULL, before_json TEXT NOT NULL,
 after_json TEXT NOT NULL, preview_token TEXT NOT NULL, state TEXT NOT NULL,
 result_revision INTEGER, reason TEXT NOT NULL, UNIQUE(kb_id,actor,idempotency_key)
);
CREATE TABLE IF NOT EXISTS pilot_entity_audit (
 audit_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL, kb_id TEXT NOT NULL,
 actor TEXT NOT NULL, action TEXT NOT NULL, reason TEXT NOT NULL,
 revision INTEGER NOT NULL, affected_json TEXT NOT NULL
);
ALTER TABLE pilot_entity_audit ADD COLUMN IF NOT EXISTS created_at TEXT;
"""
NEWEST = {
    "pilot_entity_revisions": "revision",
    "pilot_entity_assignments": "target_id",
    "pilot_entity_operations": "reason",
    "pilot_entity_audit": "created_at",
}
_LOCK = threading.Lock()
_READY: set[int] = set()


def initialize(state: Any) -> None:
    key = cache_key.of(state.backend)
    if key in _READY:
        return
    with _LOCK:
        if key in _READY:
            return
        with workspace_scope.pool(), workspace_scope.system(), state.backend.conn as conn:
            if not _present(conn):
                lock(conn)
                conn.executescript(SCHEMA)
        _READY.add(key)


def _present(conn: Any) -> bool:
    rows = conn.execute(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = ANY(?)",
        (list(NEWEST),),
    ).fetchall()
    return set(NEWEST.items()) <= {(str(row[0]), str(row[1])) for row in rows}


def lock(conn: Any) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(721119860)")
