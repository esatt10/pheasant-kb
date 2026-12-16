"""Private current-cut receipts for indexed composition evidence.

These receipts do not retain source bytes and are not historical replay.
Reads require the exact composition revisions and source versions still to
exist and remain authorized for the verified subject.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime

from pheasant.persistence import fluid as metadata_store
from pheasant.persistence import fluid_evidence as store


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _occurrence(row):
    return {
        "origin": row["origin"],
        "document_id": row["artifact_id"],
        "chunk_id": row["chunk_id"],
        "chunk_sha256": hashlib.sha256(row["text"].encode("utf-8")).hexdigest(),
        "source": row.get("source_id", row.get("source")),
        "path": row["path"],
        "sha256": row["sha256"],
        "permitted_paths": row["permitted_paths"],
    }


def record(
    fluid,
    actor,
    *,
    kind,
    composition_id,
    question,
    limit,
    result,
    citations=(),
    idempotency_key=None,
    origins=None,
):
    """Record a run, folding retries only when both request and evidence agree."""
    if kind not in {"search", "ask"}:
        raise ValueError("unsupported evidence kind")
    key = uuid.uuid4().hex if idempotency_key is None else idempotency_key
    if not isinstance(key, str) or not key.strip() or len(key) > 256:
        raise ValueError("invalid idempotency key")
    returned = [_occurrence(row) for row in result["results"]]
    cited = {(row["origin"], row["artifact_id"], row["chunk_id"]) for row in citations}
    occurrences = [
        {
            **entry,
            "stages": (
                ["returned", "supplied", "cited"]
                if (entry["origin"], entry["document_id"], entry["chunk_id"]) in cited
                else ["returned", "supplied"]
                if kind == "ask"
                else ["returned"]
            ),
        }
        for entry in returned
    ]
    request = {
        "kind": kind,
        "composition_id": composition_id,
        "question": question,
        "limit": limit,
        "origins": sorted(origins) if origins is not None else None,
    }
    receipt = {
        **request,
        "revision": result["revision"],
        "reference_revisions": result["reference_revisions"],
        "occurrences": occurrences,
        "retention": "current indexed cut; no historical replay",
    }
    store.initialize(fluid.state)
    with fluid.state.backend.conn as conn:
        metadata_store.lock(conn)
        prior = conn.execute(
            "SELECT run_id,request_json,receipt_json FROM fluid_evidence_receipts "
            "WHERE owner=? AND idempotency_key=?",
            (actor, key),
        ).fetchone()
        if prior:
            if prior[1] != _json(request) or prior[2] != _json(receipt):
                raise ValueError("idempotency key reused or retained evidence changed")
            return prior[0]
        run_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO fluid_evidence_receipts "
            "(run_id,owner,idempotency_key,request_json,receipt_json,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (run_id, actor, key, _json(request), _json(receipt), datetime.now(UTC).isoformat()),
        )
    return run_id


def _authorize(fluid, actor, receipt):
    current = fluid.explain(actor, receipt["composition_id"])
    if (
        current["revision"] != receipt["revision"]
        or current["revisions"] != receipt["reference_revisions"]
    ):
        raise ValueError("receipt composition revision unavailable")
    docs = {(d["origin"], d["id"]): d for d in current["documents"][receipt["composition_id"]]}
    for occurrence in receipt["occurrences"]:
        doc = docs.get((occurrence["origin"], occurrence["document_id"]))
        if not doc or doc["permitted_paths"] != occurrence["permitted_paths"]:
            raise ValueError("receipt evidence unavailable")
        rows = fluid.state.rows(
            "SELECT f.text FROM chunks_fts f JOIN artifacts a ON a.id=f.artifact_id "
            "WHERE f.chunk_id=? AND f.artifact_id=? AND f.source_id=? "
            "AND a.relative_path=? AND a.sha256=?",
            (
                occurrence["chunk_id"],
                occurrence["document_id"],
                occurrence["source"],
                occurrence["path"],
                occurrence["sha256"],
            ),
        )
        if (
            not rows
            or hashlib.sha256(rows[0]["text"].encode("utf-8")).hexdigest()
            != occurrence["chunk_sha256"]
        ):
            raise ValueError("receipt retained version unavailable")


def get(fluid, actor, run_id):
    store.initialize(fluid.state)
    rows = fluid.state.rows(
        "SELECT receipt_json FROM fluid_evidence_receipts WHERE owner=? AND run_id=?",
        (actor, run_id),
    )
    if not rows:
        raise ValueError("receipt unavailable")
    receipt = json.loads(rows[0]["receipt_json"])
    _authorize(fluid, actor, receipt)
    return {"run_id": run_id, **receipt}


def reverse(fluid, actor, origin, document_id):
    if not origin or not document_id:
        raise ValueError("origin and document_id required")
    store.initialize(fluid.state)
    rows = fluid.state.rows(
        "SELECT run_id,receipt_json FROM fluid_evidence_receipts "
        "WHERE owner=? ORDER BY created_at DESC",
        (actor,),
    )
    found = []
    for row in rows:
        receipt = json.loads(row["receipt_json"])
        if not any(
            o["origin"] == origin and o["document_id"] == document_id
            for o in receipt["occurrences"]
        ):
            continue
        try:
            _authorize(fluid, actor, receipt)
        except ValueError:
            continue
        found.append({"run_id": row["run_id"], **receipt})
    return {"receipts": found}
