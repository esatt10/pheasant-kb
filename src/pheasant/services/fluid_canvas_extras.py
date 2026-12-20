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


def attach_cursor(conn: Any, owner: str, board_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    undo_stack, redo_stack = load_cursor(conn, owner, board_id)
    payload["can_undo"] = bool(undo_stack)
    payload["can_redo"] = bool(redo_stack)
    payload["undo_operation_id"] = undo_stack[-1] if undo_stack else None
    payload["redo_operation_id"] = redo_stack[-1] if redo_stack else None
    return payload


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


def resolve_proposal(canvas: Any, conn: Any, board_id: str, proposal_id: str, accept: bool) -> dict:
    board = canvas._board(conn, board_id)
    row = conn.execute(
        "SELECT actions_json, status FROM fluid_board_proposals "
        "WHERE owner=? AND board_id=? AND proposal_id=?",
        (canvas.actor, board_id, proposal_id),
    ).fetchone()
    if not row or row[1] != "pending":
        raise ValueError("proposal unavailable or already resolved")
    if not accept:
        conn.execute(
            "UPDATE fluid_board_proposals SET status='dismissed' "
            "WHERE owner=? AND board_id=? AND proposal_id=?",
            (canvas.actor, board_id, proposal_id),
        )
        return {
            "proposal_id": proposal_id,
            "status": "dismissed",
            "board": canvas._visible(conn, board),
        }
    for action in json.loads(row[0]):
        canvas._change(conn, board, action)
    canvas._check(conn, board)
    board["revision"] += 1
    op_id = f"proposal-{proposal_id}"
    before = canvas._board(conn, board_id)
    conn.execute(
        "UPDATE fluid_boards SET revision=?,snapshot=? WHERE owner=? AND id=?",
        (board["revision"], _json(board), canvas.actor, board_id),
    )
    conn.execute(
        "INSERT INTO fluid_board_revisions(owner,board_id,revision,snapshot) VALUES(?,?,?,?)",
        (canvas.actor, board_id, board["revision"], _json(board)),
    )
    conn.execute(
        "INSERT INTO fluid_board_operations(owner,board_id,operation_id,request,"
        "before_snapshot,result_revision) VALUES(?,?,?,?,?,?)",
        (
            canvas.actor,
            board_id,
            op_id,
            _json({"proposal_id": proposal_id}),
            _json(before),
            board["revision"],
        ),
    )
    record_operation(conn, canvas.actor, board_id, op_id, "proposal")
    conn.execute(
        "UPDATE fluid_board_proposals SET status='accepted' "
        "WHERE owner=? AND board_id=? AND proposal_id=?",
        (canvas.actor, board_id, proposal_id),
    )
    return {"proposal_id": proposal_id, "status": "accepted", "board": canvas._visible(conn, board)}


def check_evidence(
    conn: Any, actor: str, reference: Any, live_fn: Any, scope_fn: Any, fluid: Any
) -> None:
    import hashlib

    keys = (
        "task_id",
        "run_id",
        "origin",
        "document_id",
        "chunk_id",
        "source",
        "path",
        "sha256",
        "chunk_sha256",
    )
    if not isinstance(reference, dict) or any(
        not isinstance(reference.get(k), str) or not reference[k] for k in keys
    ):
        raise ValueError("invalid evidence reference")
    generation = reference.get("generation")
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
        raise ValueError("task generation required")
    row = conn.execute(
        "SELECT id,composition_id,generation,status,created_at,expires_at,scope_json,spec_json "
        "FROM fluid_tasks WHERE owner=? AND id=?",
        (actor, reference["task_id"]),
    ).fetchone()
    task = live_fn(dict(row) if row else None, generation)
    current = scope_fn(fluid, actor, conn, task["composition_id"], task.get("spec_json"))
    if current != json.loads(task["scope_json"]):
        raise ValueError("task snapshot unavailable or changed")
    owner = _json([actor, "task", reference["task_id"], generation])
    receipt = conn.execute(
        "SELECT receipt_json FROM fluid_evidence_receipts WHERE owner=? AND run_id=?",
        (owner, reference["run_id"]),
    ).fetchone()
    if not receipt:
        raise ValueError("evidence unavailable")
    occurrence = next(
        (
            item
            for item in json.loads(receipt[0])["occurrences"]
            if all(item.get(k) == reference[k] for k in keys[2:])
        ),
        None,
    )
    if occurrence is None:
        raise ValueError("evidence unavailable")
    rows = conn.execute(
        "SELECT f.text FROM chunks_fts f JOIN artifacts a ON a.id=f.artifact_id "
        "WHERE f.chunk_id=? AND f.artifact_id=? AND f.source_id=? "
        "AND a.relative_path=? AND a.sha256=?",
        (
            reference["chunk_id"],
            reference["document_id"],
            reference["source"],
            reference["path"],
            reference["sha256"],
        ),
    ).fetchall()
    if (
        not rows
        or hashlib.sha256(rows[0]["text"].encode()).hexdigest() != reference["chunk_sha256"]
    ):
        raise ValueError("evidence unavailable")
