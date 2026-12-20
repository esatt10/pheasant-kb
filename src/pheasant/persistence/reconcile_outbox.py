from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

MAX_CHANGED = 2000


def _now() -> str:
    return datetime.now(UTC).isoformat()


def enqueue(state: Any, kb_id: str, source_id: str, mark: Any, payload: dict[str, Any]) -> int:
    from pheasant.persistence.commit_fence import current_seq

    seq = int(mark.seq) if mark is not None else current_seq(state)
    changed = payload.get("changed")
    body = {
        "mode": payload.get("mode"),
        "manifest_sha256": payload.get("manifest_sha256"),
        "changed": sorted(changed)[:MAX_CHANGED]
        if changed and len(changed) <= MAX_CHANGED
        else None,
    }
    state.conn.execute(
        "INSERT INTO reconcile_outbox(kb_id,source_id,seq,partition,payload_json,created_at)"
        " VALUES(?,?,?,?,?,?) ON CONFLICT(kb_id,source_id,seq) DO UPDATE SET"
        " payload_json=CASE WHEN reconcile_outbox.done_at IS NULL THEN ?"
        " ELSE excluded.payload_json END,"
        " created_at=excluded.created_at, done_at=NULL",
        (
            kb_id,
            source_id,
            seq,
            int(payload.get("partition") or 0),
            json.dumps(body),
            _now(),
            json.dumps({**body, "mode": "full", "changed": None}),
        ),
    )
    return seq


def complete(state: Any, kb_id: str, source_id: str, upto: int | None = None) -> int:
    from pheasant.persistence import commit_fence

    params: list[Any] = [_now(), kb_id, source_id]
    clause = ""
    if upto is not None:
        clause = " AND seq<=?"
        params.append(int(upto))
    with state.conn:
        commit_fence.check(state)
        cursor = state.conn.execute(
            "UPDATE reconcile_outbox SET done_at=? WHERE kb_id=? AND source_id=?"
            f" AND done_at IS NULL{clause}",
            tuple(params),
        )
    return int(getattr(cursor, "rowcount", 0) or 0)


def owed(state: Any, kb_id: str, source_id: str) -> list[dict[str, Any]]:
    rows = state.rows(
        "SELECT seq, payload_json, created_at FROM reconcile_outbox"
        " WHERE kb_id=? AND source_id=? AND done_at IS NULL ORDER BY seq",
        (kb_id, source_id),
    )
    return [
        {"seq": int(r["seq"]), "created_at": r["created_at"], **json.loads(r["payload_json"])}
        for r in rows
    ]


def lag(state: Any, kb_id: str) -> dict[str, Any]:
    try:
        rows = state.rows(
            "SELECT source_id, COUNT(*) AS n, MIN(created_at) AS oldest FROM reconcile_outbox"
            " WHERE kb_id=? AND done_at IS NULL GROUP BY source_id",
            (kb_id,),
        )
    except Exception:  # noqa: BLE001 - a region before the table owes nothing
        return {"pending": 0, "oldest_seconds": None, "sources": []}
    pending = sum(int(r["n"]) for r in rows)
    oldest = min((str(r["oldest"]) for r in rows), default=None)
    age = None
    if oldest:
        age = max(0.0, (datetime.now(UTC) - datetime.fromisoformat(oldest)).total_seconds())
    return {
        "pending": pending,
        "oldest_seconds": round(age, 1) if age is not None else None,
        "sources": sorted(str(r["source_id"]) for r in rows),
    }
