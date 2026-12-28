from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

MAX_CHANGED = 2000

MEANING = "meaning"
MEANING_SEQ = -1


def _now() -> str:
    return datetime.now(UTC).isoformat()


def enqueue(state: Any, kb_id: str, source_id: str, mark: Any, payload: dict[str, Any]) -> int:
    from pheasant.persistence.commit_fence import current_seq

    seq = int(mark.seq) if mark is not None else current_seq(state)
    changed = payload.get("changed")
    body = {
        "mode": payload.get("mode"),
        "manifest_sha256": payload.get("manifest_sha256"),
        "changed": sorted(changed) if changed is not None and len(changed) <= MAX_CHANGED else None,
    }
    waiting = state.rows(
        "SELECT payload_json FROM reconcile_outbox WHERE kb_id=? AND source_id=? AND seq=?"
        " AND done_at IS NULL FOR UPDATE",
        (kb_id, source_id, seq),
    )
    if waiting:
        body = _merged(json.loads(waiting[0]["payload_json"]), body)
    state.conn.execute(
        "INSERT INTO reconcile_outbox(kb_id,source_id,seq,partition,payload_json,created_at)"
        " VALUES(?,?,?,?,?,?) ON CONFLICT(kb_id,source_id,seq) DO UPDATE SET"
        " payload_json=excluded.payload_json,"
        " created_at=CASE WHEN reconcile_outbox.done_at IS NULL"
        " THEN reconcile_outbox.created_at ELSE excluded.created_at END, done_at=NULL",
        (
            kb_id,
            source_id,
            seq,
            int(payload.get("partition") or 0),
            json.dumps(body),
            _now(),
        ),
    )
    return seq


def _merged(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    known = [row["changed"] for row in (before, after) if row.get("mode") != "full"]
    changed = sorted({key for keys in known for key in keys or ()})
    if len(known) < 2 or None in known or len(changed) > MAX_CHANGED:
        return {**after, "mode": "full", "changed": None}
    return {**after, "changed": changed}


def complete(state: Any, kb_id: str, source_id: str, upto: int | None = None) -> int:
    from pheasant.persistence import commit_fence

    with state.conn:
        commit_fence.check(state)
        return mark_done(state, kb_id, source_id, upto)


def mark_done(state: Any, kb_id: str, source_id: str, upto: int | None = None) -> int:
    params: list[Any] = [_now(), kb_id, source_id]
    clause = ""
    if upto is not None:
        clause = " AND seq<=?"
        params.append(int(upto))
    cursor = state.conn.execute(
        "UPDATE reconcile_outbox SET done_at=? WHERE kb_id=? AND source_id=?"
        f" AND kind='links' AND done_at IS NULL{clause}",
        tuple(params),
    )
    return int(getattr(cursor, "rowcount", 0) or 0)


def owed(state: Any, kb_id: str, source_id: str) -> list[dict[str, Any]]:
    rows = state.rows(
        "SELECT seq, payload_json, created_at FROM reconcile_outbox"
        " WHERE kb_id=? AND source_id=? AND kind='links' AND done_at IS NULL ORDER BY seq",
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
            " WHERE kb_id=? AND kind='links' AND done_at IS NULL GROUP BY source_id",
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


def owe_meaning(state: Any, kb_id: str, source_id: str, partition: int, passages: int) -> None:
    if passages <= 0:
        return
    body = {"rev": uuid.uuid4().hex, "left": int(passages), "blocked": None}
    with state.conn:
        state.conn.execute(
            "INSERT INTO reconcile_outbox"
            "(kb_id,source_id,seq,partition,payload_json,created_at,kind) VALUES(?,?,?,?,?,?,?)"
            " ON CONFLICT(kb_id,source_id,seq) DO UPDATE SET"
            " partition=excluded.partition, done_at=NULL,"
            " created_at=CASE WHEN reconcile_outbox.done_at IS NULL"
            " THEN reconcile_outbox.created_at ELSE excluded.created_at END,"
            " payload_json=CASE WHEN reconcile_outbox.done_at IS NULL THEN"
            " (reconcile_outbox.payload_json::jsonb || jsonb_build_object('rev', ?::text,"
            " 'left', (reconcile_outbox.payload_json::jsonb->>'left')::bigint + ?::bigint))::text"
            " ELSE excluded.payload_json END",
            (
                kb_id,
                source_id,
                MEANING_SEQ,
                int(partition),
                json.dumps(body),
                _now(),
                MEANING,
                body["rev"],
                int(passages),
            ),
        )


def _meaning_row(row: Any) -> dict[str, Any]:
    return {
        "source_id": str(row["source_id"]),
        "since": row["created_at"],
        **json.loads(row["payload_json"]),
    }


def meaning_owed(
    state: Any, kb_id: str, *, owner: str | None = None, source_id: str | None = None
) -> list[dict[str, Any]]:
    join, clause = "", ""
    params: list[Any] = [kb_id, MEANING]
    if owner is not None:
        join = " JOIN partition_epoch p ON p.partition=o.partition"
        clause += " AND p.owner=?"
        params.append(owner)
    if source_id is not None:
        clause += " AND o.source_id=?"
        params.append(source_id)
    try:
        rows = state.rows(
            f"SELECT o.source_id, o.created_at, o.payload_json FROM reconcile_outbox o{join}"
            f" WHERE o.kb_id=? AND o.kind=? AND o.done_at IS NULL{clause} ORDER BY o.source_id",
            tuple(params),
        )
    except Exception:  # noqa: BLE001 - a region before the column owes nothing
        return []
    return [_meaning_row(row) for row in rows]


def note_meaning(
    state: Any, kb_id: str, source_id: str, *, done: int = 0, blocked: str | None = None
) -> None:
    state.execute(
        "UPDATE reconcile_outbox SET payload_json=(payload_json::jsonb || jsonb_build_object("
        "'left', GREATEST(0, (payload_json::jsonb->>'left')::bigint - ?::bigint),"
        " 'blocked', ?::text))::text"
        " WHERE kb_id=? AND source_id=? AND seq=? AND kind=? AND done_at IS NULL",
        (int(done), blocked, kb_id, source_id, MEANING_SEQ, MEANING),
    )


def count_meaning(state: Any, kb_id: str, source_id: str, rev: str, left: int) -> None:
    state.execute(
        "UPDATE reconcile_outbox SET payload_json=(payload_json::jsonb ||"
        " jsonb_build_object('left', ?::bigint))::text"
        " WHERE kb_id=? AND source_id=? AND seq=? AND kind=? AND done_at IS NULL"
        " AND payload_json::jsonb->>'rev'=?",
        (int(left), kb_id, source_id, MEANING_SEQ, MEANING, rev),
    )


def finish_meaning(
    state: Any, kb_id: str, source_id: str, rev: str, lance_version: int | None
) -> bool:
    now = _now()
    with state.conn:
        cursor = state.conn.execute(
            "UPDATE reconcile_outbox SET done_at=? WHERE kb_id=? AND source_id=? AND seq=?"
            " AND kind=? AND done_at IS NULL AND payload_json::jsonb->>'rev'=?",
            (now, kb_id, source_id, MEANING_SEQ, MEANING, rev),
        )
        settled = bool(int(getattr(cursor, "rowcount", 0) or 0))
        if settled and lance_version is not None:
            state.conn.execute(
                "UPDATE source_watermark SET lance_version=GREATEST("
                "COALESCE(lance_version, 0), ?) WHERE kb_id=? AND source_id=?",
                (int(lance_version), kb_id, source_id),
            )
    return settled


def want_first(state: Any, kb_id: str, source_id: str, chunk_ids: list[str]) -> None:
    state.execute(
        "UPDATE reconcile_outbox SET payload_json=(payload_json::jsonb ||"
        " jsonb_build_object('first', ?::jsonb))::text"
        " WHERE kb_id=? AND source_id=? AND seq=? AND kind=? AND done_at IS NULL",
        (json.dumps(chunk_ids), kb_id, source_id, MEANING_SEQ, MEANING),
    )
