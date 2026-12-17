"""Durable intent to publish or remove an artifact's file projection."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime
from typing import Any


def enqueue(state: Any, kb: str, folder: str, operation: str, payload: dict) -> str:
    revision = secrets.token_hex(16)
    # The caller owns the transaction, together with the saved-artifact row.
    state.conn.execute(
        "INSERT INTO artifact_outbox(kb_id,folder,revision,operation,payload_json,created_at) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(kb_id,folder) DO UPDATE SET "
        "revision=excluded.revision,operation=excluded.operation,payload_json=excluded.payload_json,"
        "created_at=excluded.created_at,last_error=NULL",
        (
            kb,
            folder,
            revision,
            operation,
            json.dumps(payload),
            datetime.now(UTC).isoformat(),
        ),
    )
    if operation in ("publish", "remove"):
        state.conn.execute(
            "UPDATE artifact_receipts SET outcome='superseded' WHERE kb_id=? AND target=?"
            " AND outcome IN ('received','projected','removed')",
            (kb, hashlib.sha256(folder.encode()).hexdigest()),
        )
    return revision


def pending(state: Any, kb: str, limit: int = 20) -> list[dict]:
    return [
        dict(r)
        for r in state.rows(
            "SELECT * FROM artifact_outbox WHERE kb_id=? ORDER BY created_at,folder LIMIT ?",
            (kb, limit),
        )
    ]


def pending_in_region(state: Any, configured: str, limit: int = 20) -> list[dict]:
    """Pending intents of the configured knowledge base and of every pooled one.

    A pooled knowledge base's artifacts are its own (``<kb>~artifacts``), and
    the region's one writer projects them all.
    """

    return [
        dict(r)
        for r in state.rows(
            "SELECT * FROM artifact_outbox WHERE kb_id=? OR kb_id IN "
            "(SELECT kb_id FROM knowledge_base_lifecycle) "
            "ORDER BY created_at,folder LIMIT ?",
            (configured, limit),
        )
    ]
