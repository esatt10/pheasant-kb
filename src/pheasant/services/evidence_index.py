from __future__ import annotations

import json
import os
import zlib
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import fluid_evidence as store


def strict_mode(requested: bool | None = None) -> bool:
    if requested is not None:
        return bool(requested)
    return os.environ.get("PHEASANT_STRICT_RECEIPTS") == "1"


FIELDS = (
    ("origin", ("origin",)),
    ("doc", ("document_id", "artifact_id")),
    ("chunk", ("chunk_id",)),
    ("source", ("source", "source_id")),
    ("path", ("path", "relative_path")),
    ("sha", ("sha256",)),
    ("csha", ("chunk_sha256",)),
)


def _known(conn: Any, words: list[tuple[str, str]]) -> dict[tuple[str, str], int]:
    values = sorted({value for _kind, value in words})
    wanted = set(words)
    rows = conn.execute(
        "SELECT id, kind, value FROM evidence_dictionary WHERE value = ANY(?::text[])", (values,)
    ).fetchall()
    return {
        (str(row[1]), str(row[2])): int(row[0])
        for row in rows
        if (str(row[1]), str(row[2])) in wanted
    }


def _interned(conn: Any, words: set[tuple[str, str]]) -> dict[tuple[str, str], int]:
    if not words:
        return {}
    ids = _known(conn, sorted(words))
    if missing := sorted(words - set(ids)):
        conn.executemany(
            "INSERT INTO evidence_dictionary(kind, value) VALUES(?, ?) "
            "ON CONFLICT(kind, value) DO NOTHING",
            missing,
        )
        ids.update(_known(conn, missing))
    return ids


def record_compact(
    state: Any,
    owner: str,
    run_id: str,
    *,
    kind: str,
    query: str,
    occurrences: list[dict[str, Any]],
    strict: bool = False,
) -> dict[str, Any]:
    store.initialize(state)
    now = datetime.now(UTC).isoformat()
    try:
        with state.backend.conn as conn:
            read = [
                (
                    [
                        (kind, str(next((occ[n] for n in names if occ.get(n)), "")))
                        for kind, names in FIELDS
                    ],
                    [str(stage) for stage in occ.get("stages") or ["returned"]],
                )
                for occ in occurrences
            ]
            ids = _interned(
                conn,
                {word for words, _stages in read for word in words}
                | {("stage", stage) for _words, stages in read for stage in stages},
            )
            encoded = [
                [*(ids[word] for word in words), [ids["stage", stage] for stage in stages]]
                for words, stages in read
            ]
            conn.executemany(
                "INSERT INTO evidence_postings("
                "origin, document_id, chunk_id, sha256, run_id, owner, stage, created_at"
                ") VALUES(?,?,?,?,?,?,?,?)",
                [
                    (words[0][1], words[1][1], words[2][1], words[5][1], run_id, owner, stage, now)
                    for words, stages in read
                    for stage in stages
                ],
            )
            blob = zlib.compress(
                json.dumps(encoded, separators=(",", ":")).encode("utf-8"), level=6
            )
            conn.execute(
                "INSERT INTO evidence_receipts_v2("
                "run_id, owner, kind, query_text, codec, payload_bytes, created_at"
                ") VALUES(?,?,?,?,?,?,?) ON CONFLICT(run_id) DO NOTHING",
                (run_id, owner, kind, query, "zlib-dict-v1", blob, now),
            )
        return {"run_id": run_id, "codec": "zlib-dict-v1", "postings": len(occurrences)}
    except Exception as exc:
        if strict_mode(strict):
            raise RuntimeError(f"RECEIPT_UNAVAILABLE: {exc}") from exc
        return {"run_id": run_id, "status": "degraded", "error": str(exc)[:200]}


def reverse_by_document(
    state: Any, owner: str, origin: str, document_id: str, limit: int = 50
) -> list[dict[str, Any]]:
    store.initialize(state)
    rows = state.rows(
        "SELECT p.run_id, p.chunk_id, p.sha256, p.stage, p.created_at, "
        "r.kind, r.query_text "
        "FROM evidence_postings p "
        "LEFT JOIN evidence_receipts_v2 r ON r.run_id = p.run_id "
        "WHERE p.owner=? AND p.origin=? AND p.document_id=? "
        "ORDER BY p.created_at DESC LIMIT ?",
        (owner, origin, document_id, max(1, min(int(limit), 200))),
    )
    return [dict(r) for r in rows]


def decode_receipt(state: Any, owner: str, run_id: str) -> dict[str, Any] | None:
    store.initialize(state)
    rows = state.rows(
        "SELECT run_id, kind, query_text, codec, payload_bytes, created_at "
        "FROM evidence_receipts_v2 WHERE owner=? AND run_id=?",
        (owner, run_id),
    )
    if not rows:
        return None
    row = rows[0]
    raw_bytes = bytes(row["payload_bytes"])
    encoded = json.loads(zlib.decompress(raw_bytes).decode("utf-8"))
    ids = sorted(
        {
            val
            for entry in encoded
            for item in entry
            for val in (item if isinstance(item, list) else [item])
        }
    )
    if not ids:
        vocab: dict[int, str] = {}
    else:
        vocab_rows = state.rows(
            "SELECT id, value FROM evidence_dictionary WHERE id = ANY(?::int[])", (ids,)
        )
        vocab = {int(v["id"]): str(v["value"]) for v in vocab_rows}
    occurrences = [
        {
            "origin": vocab.get(e[0], ""),
            "document_id": vocab.get(e[1], ""),
            "chunk_id": vocab.get(e[2], ""),
            "source": vocab.get(e[3], ""),
            "path": vocab.get(e[4], ""),
            "sha256": vocab.get(e[5], ""),
            "chunk_sha256": vocab.get(e[6], ""),
            "stages": [vocab.get(s, "") for s in e[7]],
        }
        for e in encoded
    ]
    return {
        "run_id": str(row["run_id"]),
        "kind": str(row["kind"]),
        "question": str(row["query_text"]),
        "codec": str(row["codec"]),
        "created_at": str(row["created_at"]),
        "occurrences": occurrences,
    }
