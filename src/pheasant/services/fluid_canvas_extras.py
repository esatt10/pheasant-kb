"""Typed assertions, multi-step undo/redo, and agent proposal tray helpers for Canvas."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

ASSERTION_TYPES = frozenset({"claim", "decision", "question", "risk", "note"})
EDGE_RELATIONS = frozenset({"supports", "contradicts", "depends_on", "refines", "relates_to"})
MAX_PROPOSAL_ACTIONS = 40
MAX_UNDO_DEPTH = 100


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def load_cursor(conn: Any, owner: str, board_id: str) -> tuple[list[str], list[str]]:
    row = conn.execute(
        "SELECT undo_stack_json, redo_stack_json FROM fluid_board_history_cursor "
        "WHERE owner=? AND board_id=?",
        (owner, board_id),
    ).fetchone()
    if not row:
        return [], []
    return list(json.loads(row[0] or "[]")), list(json.loads(row[1] or "[]"))


def save_cursor(
    conn: Any, owner: str, board_id: str, undo_stack: list[str], redo_stack: list[str]
) -> None:
    conn.execute(
        "INSERT INTO fluid_board_history_cursor(owner, board_id, undo_stack_json, redo_stack_json) "
        "VALUES(?,?,?,?) ON CONFLICT(owner, board_id) DO UPDATE SET "
        "undo_stack_json=excluded.undo_stack_json, redo_stack_json=excluded.redo_stack_json",
        (
            owner,
            board_id,
            _json(undo_stack[-MAX_UNDO_DEPTH:]),
            _json(redo_stack[-MAX_UNDO_DEPTH:]),
        ),
    )


def record_operation(conn: Any, owner: str, board_id: str, operation_id: str, kind: str) -> None:
    if kind in {"undo", "redo"}:
        return
    undo_stack, _ = load_cursor(conn, owner, board_id)
    undo_stack.append(operation_id)
    save_cursor(conn, owner, board_id, undo_stack, [])


def apply_redo(conn: Any, owner: str, board: dict[str, Any], target: str | None = None) -> None:
    undo_stack, redo_stack = load_cursor(conn, owner, board["id"])
    if not redo_stack:
        raise ValueError("nothing to redo")
    op_id = target or redo_stack[-1]
    if redo_stack[-1] != op_id:
        raise ValueError("redo requires the most recently undone operation")
    row = conn.execute(
        "SELECT result_revision FROM fluid_board_operations "
        "WHERE owner=? AND board_id=? AND operation_id=?",
        (owner, board["id"], op_id),
    ).fetchone()
    if not row:
        raise ValueError("redo operation unavailable")
    snap_row = conn.execute(
        "SELECT snapshot FROM fluid_board_revisions WHERE owner=? AND board_id=? AND revision=?",
        (owner, board["id"], row[0]),
    ).fetchone()
    if not snap_row:
        raise ValueError("redo snapshot unavailable")
    saved = json.loads(snap_row[0])
    board.update({k: saved[k] for k in ("cards", "edges", "selected")})
    redo_stack.pop()
    undo_stack.append(op_id)
    save_cursor(conn, owner, board["id"], undo_stack, redo_stack)


def record_undo_cursor(conn: Any, owner: str, board_id: str, op_id: str) -> None:
    undo_stack, redo_stack = load_cursor(conn, owner, board_id)
    if undo_stack and undo_stack[-1] == op_id:
        undo_stack.pop()
    if not redo_stack or redo_stack[-1] != op_id:
        redo_stack.append(op_id)
    save_cursor(conn, owner, board_id, undo_stack, redo_stack)


def build_assertion(action: dict[str, Any]) -> dict[str, Any]:
    raw = action.get("assertion")
    if not isinstance(raw, dict):
        raise ValueError("assertion object required")
    kind = str(raw.get("type") or "claim").strip().lower()
    if kind not in ASSERTION_TYPES:
        raise ValueError(f"assertion type must be one of {sorted(ASSERTION_TYPES)}")
    text = str(raw.get("text") or "").strip()
    if not text or len(text) > 2000:
        raise ValueError("assertion text must be between 1 and 2000 characters")
    status = str(raw.get("status") or "draft").strip().lower()
    if status not in {"draft", "verified", "contested", "superseded"}:
        status = "draft"
    return {
        "type": kind,
        "text": text,
        "status": status,
        "excerpt": str(raw.get("excerpt") or "")[:600] or None,
    }


def list_proposals(conn: Any, owner: str, board_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT proposal_id, proposer, summary, actions_json, status, created_at "
        "FROM fluid_board_proposals WHERE owner=? AND board_id=? ORDER BY created_at DESC LIMIT 50",
        (owner, board_id),
    ).fetchall()
    return [
        {
            "proposal_id": r[0],
            "proposer": r[1],
            "summary": r[2],
            "actions": json.loads(r[3]),
            "status": r[4],
            "created_at": r[5],
        }
        for r in rows
    ]


def create_proposal(
    conn: Any, owner: str, board_id: str, proposer: str, summary: str, actions: list[dict[str, Any]]
) -> dict[str, Any]:
    if not summary or len(summary) > 500:
        raise ValueError("proposal summary required (max 500 chars)")
    if not isinstance(actions, list) or not 1 <= len(actions) <= MAX_PROPOSAL_ACTIONS:
        raise ValueError(f"proposal requires 1..{MAX_PROPOSAL_ACTIONS} actions")
    pid = uuid.uuid4().hex
    now = datetime.now(UTC).isoformat()
    conn.execute(
        "INSERT INTO fluid_board_proposals(owner, board_id, proposal_id, proposer, summary, "
        "actions_json, status, created_at) VALUES(?,?,?,?,?,?,?,?)",
        (
            owner,
            board_id,
            pid,
            proposer[:128] or "agent",
            summary.strip(),
            _json(actions),
            "pending",
            now,
        ),
    )
    return {
        "proposal_id": pid,
        "proposer": proposer[:128] or "agent",
        "summary": summary.strip(),
        "actions": actions,
        "status": "pending",
        "created_at": now,
    }
