"""Private receipts and bounded retained indexed passages.

Current-cut reads require the original indexed version. Historical reads
require retained passages and current authorization for every referenced path.
They do not fetch sources or reproduce a historical search index.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta

from pheasant.persistence import fluid as metadata_store
from pheasant.persistence import fluid_evidence as store

MAX_SNAPSHOT_BYTES = 1024 * 1024
RETENTION = timedelta(hours=24)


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
        **({"retrieved_by": row["retrieved_by"]} if row.get("retrieved_by") else {}),
    }


def purge_expired(state):
    """Purge expired snapshots and tombstone expired tasks using the existing scheduler."""
    store.initialize(state)
    now = datetime.now(UTC).isoformat()
    with state.backend.conn as conn:
        metadata_store.lock(conn)
        if conn.execute("SELECT to_regclass('fluid_tasks')").fetchone()[0]:
            # Older pilot tables predate multi-input task metadata.
            conn.execute("ALTER TABLE fluid_tasks ADD COLUMN IF NOT EXISTS spec_json TEXT")
            rows = conn.execute(
                "SELECT owner,id,generation FROM fluid_tasks "
                "WHERE status='active' AND expires_at<=?",
                (now,),
            ).fetchall()
            for row in rows:
                owner = _json([row[0], "task", row[1], row[2]])
                conn.execute("DELETE FROM fluid_evidence_versions WHERE owner=?", (owner,))
                conn.execute("DELETE FROM fluid_evidence_receipts WHERE owner=?", (owner,))
                conn.execute(
                    "UPDATE fluid_tasks SET status='expired',generation=generation+1,"
                    "scope_json='{}',spec_json=NULL WHERE owner=? AND id=?",
                    (row[0], row[1]),
                )
                if conn.execute("SELECT to_regclass('fluid_task_promotions')").fetchone()[0]:
                    conn.execute(
                        "DELETE FROM fluid_task_promotions WHERE owner=? AND task_id=?",
                        (row[0], row[1]),
                    )
        conn.execute(
            "DELETE FROM fluid_evidence_versions WHERE expires_at IS NULL OR expires_at<=?", (now,)
        )


def _retention_allowed(fluid, actor, occurrences, passages):
    """Every source and its current content policy must explicitly permit retention."""
    authorize = getattr(fluid, "authorize_retention", None)
    if not occurrences or not callable(authorize) or len(occurrences) != len(passages):
        return False
    try:
        for occurrence, passage in zip(occurrences, passages, strict=True):
            if not occurrence.get("permitted_paths") or not isinstance(passage.get("text"), str):
                return False
            for path in occurrence["permitted_paths"]:
                if not authorize(
                    actor,
                    occurrence["origin"],
                    path["source"],
                    occurrence["document_id"],
                    path["path"],
                    passage["text"],
                ):
                    return False
        return True
    except Exception:  # inability to establish permission is a refusal
        return False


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
    passages = [
        {"text": row["text"], "heading_path": row.get("heading_path")} for row in result["results"]
    ]
    snapshot = {"passages": passages}
    within_size = len(_json(snapshot).encode("utf-8")) <= MAX_SNAPSHOT_BYTES
    retained = within_size and _retention_allowed(fluid, actor, occurrences, passages)
    expires_at = datetime.now(UTC) + RETENTION
    deadline = getattr(fluid, "retention_deadline", None)
    if retained and callable(deadline):
        try:
            expires_at = min(expires_at, deadline())
        except Exception:
            retained = False
    receipt = {
        **request,
        "revision": result["revision"],
        "reference_revisions": result["reference_revisions"],
        "occurrences": occurrences,
        "retention": (
            "indexed passages retained up to 24 hours; current policy and authorization required"
            if retained
            else "historical passages not retained: source policy unavailable or size limit"
        ),
    }
    purge_expired(fluid.state)
    with fluid.state.backend.conn as conn:
        metadata_store.lock(conn)
        guard = getattr(fluid, "check_retention_transaction", None)
        if callable(guard):
            guard(conn)
        prior = conn.execute(
            "SELECT run_id,request_json,receipt_json FROM fluid_evidence_receipts "
            "WHERE owner=? AND idempotency_key=?",
            (actor, key),
        ).fetchone()
        if prior:
            previous_receipt = json.loads(prior[2])
            comparable = {key: value for key, value in receipt.items() if key != "retention"}
            prior_comparable = {
                key: value for key, value in previous_receipt.items() if key != "retention"
            }
            if prior[1] != _json(request) or prior_comparable != comparable:
                raise ValueError("idempotency key reused or retained evidence changed")
            return prior[0]
        run_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO fluid_evidence_receipts "
            "(run_id,owner,idempotency_key,request_json,receipt_json,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (run_id, actor, key, _json(request), _json(receipt), datetime.now(UTC).isoformat()),
        )
        if retained:
            conn.execute(
                "INSERT INTO fluid_evidence_versions(run_id,owner,snapshot_json,created_at,"
                "status,expires_at) "
                "VALUES(?,?,?,?,?,?)",
                (
                    run_id,
                    actor,
                    _json(snapshot),
                    datetime.now(UTC).isoformat(),
                    "pending",
                    expires_at.isoformat(),
                ),
            )
    from pheasant.services import evidence_index

    evidence_index.record_compact(
        fluid.state, actor, run_id, kind=kind, query=question, occurrences=occurrences
    )
    return run_id


def mark_retained_ready(fluid, actor, run_id):
    """Publish only if the current retention policy still permits every passage."""
    rows = fluid.state.rows(
        "SELECT r.receipt_json,v.snapshot_json,v.expires_at FROM fluid_evidence_receipts r "
        "JOIN fluid_evidence_versions v ON v.run_id=r.run_id AND v.owner=r.owner "
        "WHERE r.owner=? AND r.run_id=?",
        (actor, run_id),
    )
    if not rows:
        return
    receipt = json.loads(rows[0]["receipt_json"])
    passages = json.loads(rows[0]["snapshot_json"]).get("passages", [])
    deadline = rows[0]["expires_at"]
    if (
        not deadline
        or datetime.fromisoformat(deadline) <= datetime.now(UTC)
        or not _retention_allowed(fluid, actor, receipt["occurrences"], passages)
    ):
        fluid.state.execute(
            "DELETE FROM fluid_evidence_versions WHERE owner=? AND run_id=?", (actor, run_id)
        )
        return
    fluid.state.execute(
        "UPDATE fluid_evidence_versions SET status='ready' WHERE owner=? AND run_id=?",
        (actor, run_id),
    )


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
    from pheasant.services import evidence_index

    indexed = evidence_index.reverse_by_document(fluid.state, actor, origin, document_id)
    if indexed:
        run_ids = list(dict.fromkeys(str(r["run_id"]) for r in indexed))
        found = []
        for rid in run_ids:
            rows = fluid.state.rows(
                "SELECT receipt_json FROM fluid_evidence_receipts WHERE owner=? AND run_id=?",
                (actor, rid),
            )
            if not rows:
                continue
            receipt = json.loads(rows[0]["receipt_json"])
            try:
                _authorize(fluid, actor, receipt)
            except ValueError:
                continue
            found.append({"run_id": rid, **receipt})
        return {"receipts": found, "index": "evidence_postings"}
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


def _historical_access(fluid, actor, receipt):
    """Require the current composition to authorize every historical path."""
    deadline = receipt.get("expires_at")
    if deadline and datetime.fromisoformat(deadline) <= datetime.now(UTC):
        raise ValueError("historical evidence expired")
    current = fluid.explain(actor, receipt["composition_id"])
    docs = {
        (doc["origin"], doc["id"]): doc for doc in current["documents"][receipt["composition_id"]]
    }
    for occurrence in receipt["occurrences"]:
        doc = docs.get((occurrence["origin"], occurrence["document_id"]))
        if not doc:
            raise ValueError("historical evidence unavailable")
        current_paths = {(p["source"], p["path"]) for p in doc["permitted_paths"]}
        old_paths = {(p["source"], p["path"]) for p in occurrence["permitted_paths"]}
        if not old_paths or not old_paths <= current_paths:
            raise ValueError("historical evidence unavailable")
        if (occurrence["source"], occurrence["path"]) not in current_paths:
            raise ValueError("historical evidence unavailable")
    return current


def history(fluid, actor, run_id):
    """Read retained indexed passages, never re-fetching a source or an old index."""
    purge_expired(fluid.state)
    rows = fluid.state.rows(
        "SELECT r.receipt_json,v.snapshot_json,v.created_at,v.expires_at "
        "FROM fluid_evidence_receipts r "
        "JOIN fluid_evidence_versions v ON v.run_id=r.run_id AND v.owner=r.owner "
        "WHERE r.owner=? AND r.run_id=? AND v.status='ready'",
        (actor, run_id),
    )
    if not rows:
        raise ValueError("historical evidence unavailable or not retained")
    receipt, snapshot = json.loads(rows[0]["receipt_json"]), json.loads(rows[0]["snapshot_json"])
    receipt["expires_at"] = rows[0]["expires_at"]
    first = _historical_access(fluid, actor, receipt)
    passages = snapshot.get("passages")
    if not isinstance(passages, list) or len(passages) != len(receipt["occurrences"]):
        raise ValueError("historical evidence unavailable or incomplete")
    occurrences = []
    for occurrence, passage in zip(receipt["occurrences"], passages, strict=True):
        text = passage.get("text") if isinstance(passage, dict) else None
        if (
            not isinstance(text, str)
            or hashlib.sha256(text.encode()).hexdigest() != occurrence["chunk_sha256"]
        ):
            raise ValueError("historical evidence unavailable or corrupted")
        occurrences.append({**occurrence, **passage})
    if not _retention_allowed(fluid, actor, receipt["occurrences"], passages):
        raise ValueError("historical retention permission unavailable")
    if _historical_access(fluid, actor, receipt) != first:
        raise ValueError("authorization changed during historical read")
    return {
        "run_id": run_id,
        "kind": receipt["kind"],
        "composition_id": receipt["composition_id"],
        "question": receipt["question"],
        "revision": receipt["revision"],
        "reference_revisions": receipt["reference_revisions"],
        "limit": receipt["limit"],
        "created_at": rows[0]["created_at"],
        "expires_at": rows[0]["expires_at"],
        "occurrences": occurrences,
        "limitations": [
            "Retained indexed passages only; no historical search index or source fetch.",
            "Every referenced document and path must remain currently authorized.",
        ],
    }


def replay(fluid, actor, run_id):
    """Reconstruct the retained extractive output, without executing a search."""
    result = history(fluid, actor, run_id)
    cited = [o for o in result["occurrences"] if "cited" in o["stages"]]
    answer = (
        "\n".join(
            f"- {' '.join(o['text'].split())[:400].rstrip()} [{i}]" for i, o in enumerate(cited, 1)
        )
        if cited
        else "No eligible indexed passages matched this question."
    )
    return {
        **result,
        "answer": answer if result["kind"] == "ask" else None,
        "mode": "retained_extractive_replay"
        if result["kind"] == "ask"
        else "retained_search_results",
    }


def compare(fluid, actor, left_run_id, right_run_id):
    """Compare two authorized retained runs by stable occurrence identity."""
    left = history(fluid, actor, left_run_id)
    right = history(fluid, actor, right_run_id)

    def key(item):
        return (item["origin"], item["document_id"], item["chunk_id"], item["source"], item["path"])

    before, after = ({key(o): o for o in result["occurrences"]} for result in (left, right))
    added = [after[k] for k in sorted(after.keys() - before.keys())]
    removed = [before[k] for k in sorted(before.keys() - after.keys())]
    changed = [
        {"before": before[k], "after": after[k]}
        for k in sorted(before.keys() & after.keys())
        if (before[k]["sha256"], before[k]["chunk_sha256"])
        != (after[k]["sha256"], after[k]["chunk_sha256"])
    ]
    # Reauthorize both after comparison, before exposing either side.
    _historical_access(fluid, actor, left)
    _historical_access(fluid, actor, right)
    return {
        "left_run_id": left_run_id,
        "right_run_id": right_run_id,
        "left_question": left["question"],
        "right_question": right["question"],
        "added": added,
        "removed": removed,
        "changed": changed,
        "unchanged": len(before.keys() & after.keys()) - len(changed),
        "limitations": ["Compares retained occurrences, not a historical index replay."],
    }


def list_history(fluid, actor, limit=25):
    """List at most 50 currently authorized retained runs from a bounded scan."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise ValueError("limit must be between 1 and 50")
    purge_expired(fluid.state)
    rows = fluid.state.rows(
        "SELECT run_id FROM fluid_evidence_versions WHERE owner=? AND status='ready' "
        "ORDER BY created_at DESC LIMIT 201",
        (actor,),
    )
    items = []
    for row in rows[:200]:
        try:
            run = history(fluid, actor, row["run_id"])
        except ValueError:
            continue
        items.append(
            {
                key: run[key]
                for key in ("run_id", "kind", "composition_id", "question", "created_at")
            }
        )
        if len(items) == limit:
            break
    # Reauthorize the selected runs again just before returning summaries.
    verified = []
    for item in items:
        try:
            current = history(fluid, actor, item["run_id"])
        except ValueError:
            continue
        verified.append(
            {
                key: current[key]
                for key in ("run_id", "kind", "composition_id", "question", "created_at")
            }
        )
    return {"runs": verified, "scan_truncated": len(rows) > 200 or len(items) == limit}
