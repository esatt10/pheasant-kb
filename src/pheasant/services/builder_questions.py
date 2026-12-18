"""Authorized Question Companion reads over live Builder selections."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json

from pheasant.companion_rules import valid_span
from pheasant.persistence import fluid as fluid_storage
from pheasant.persistence import question_companions as storage


def _scope(fluid, actor, composition_id, expression, origins, target=None):
    if bool(composition_id) == (expression is not None):
        raise ValueError("provide exactly one of composition_id or expression")
    if composition_id:
        resolved = fluid.explain(actor, composition_id)
        docs = resolved["documents"][composition_id]
    else:
        fluid._actor(actor)
        with fluid.state.backend.conn as conn:
            fluid_storage.lock(conn)
            resolved = fluid._resolve(actor, fluid._heads(conn, actor), {"draft": expression}, None)
        docs = resolved["documents"]["draft"]
    if origins is not None:
        docs = [doc for doc in docs if doc["origin"] in origins]
    if target is not None:
        _, selected = _scope(fluid, actor, None, target, origins)
        members = {(d["origin"], d["id"]) for d in selected}
        docs = [doc for doc in docs if (doc["origin"], doc["id"]) in members]
    return resolved, docs


def _snapshot(fluid, actor, composition_id, expression, origins, target=None):
    scope, docs = _scope(fluid, actor, composition_id, expression, origins, target)
    companions = storage.list_current(fluid.state, [d["id"] for d in docs])
    ids = list({d["id"] for d in docs})
    artifact_rows = []
    if ids:
        placeholders = ",".join("?" for _ in ids)
        artifact_rows = fluid.state.rows(
            f"SELECT id,source_id,relative_path,sha256 FROM artifacts WHERE id IN ({placeholders})",
            tuple(ids),
        )
    live = {(r["id"], r["source_id"], r["relative_path"], r["sha256"]) for r in artifact_rows}
    chunk_ids = list(
        {
            e.get("chunk_id")
            for c in companions.values()
            for q in c.get("questions", [])
            for e in q.get("evidence", [])
            if e.get("chunk_id")
        }
    )
    chunks = {}
    for start in range(0, len(chunk_ids), 2048):
        batch = chunk_ids[start : start + 2048]
        placeholders = ",".join("?" for _ in batch)
        rows = fluid.state.rows(
            f"SELECT id,artifact_id,source_id,text FROM chunks WHERE id IN ({placeholders})",
            tuple(batch),
        )
        chunks.update((r["id"], r) for r in rows)
    items = []
    for doc in docs:
        companion = companions.get(doc["id"])
        if not companion:
            continue
        paths = doc.get("permitted_paths", [doc])
        if not paths or not all(p.get("sha256") for p in paths):
            continue
        # Artifact identity and digest must still be live. Evidence is checked
        # against chunks on that same artifact and source before disclosure.
        valid_paths = [
            path
            for path in paths
            if (doc["id"], path["source"], path["path"], path["sha256"]) in live
        ]
        if not valid_paths:
            continue
        questions = []
        for question in companion.get("questions", []):
            evidence = question.get("evidence") or []
            if not evidence:
                continue
            safe = True
            expanded = []
            for item in evidence:
                chunk = chunks.get(item.get("chunk_id"))
                if (
                    not chunk
                    or chunk["artifact_id"] != doc["id"]
                    or chunk["source_id"] != valid_paths[0]["source"]
                    or not valid_span(item, chunk["text"])
                ):
                    safe = False
                    break
                locator = item["locator"]
                excerpt = chunk["text"].encode()[locator["start"] : locator["end"]].decode()
                expanded.append({**item, "excerpt": excerpt})
            if safe:
                questions.append({**question, "evidence": expanded})
        items.append(
            {
                **companion,
                "questions": questions,
                "origin": doc["origin"],
                "artifact_id": doc["id"],
                "source": valid_paths[0]["source"],
                "path": valid_paths[0]["path"],
                "source_digest": valid_paths[0]["sha256"],
            }
        )
    # Re-resolve after reading so authorization or revision changes cannot be
    # turned into a durable grant by a companion row.
    scope_after, docs_after = _scope(fluid, actor, composition_id, expression, origins, target)
    if scope != scope_after or docs != docs_after:
        raise ValueError("scope changed during question read; refresh")
    if companions != storage.list_current(fluid.state, [d["id"] for d in docs]):
        raise ValueError("companions changed during question read; refresh")
    return items, {
        "scope": scope,
        "documents": docs,
        "composition_id": composition_id,
        "expression": expression,
        "target": target,
        "origins": sorted(origins) if origins is not None else None,
    }


def _page(items, limit, cursor, key, binding=None):
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    fingerprint = hashlib.sha256(
        json.dumps([binding, items], sort_keys=True, default=str).encode()
    ).hexdigest()
    offset = 0
    if cursor:
        if len(cursor) > 1024:
            raise ValueError("invalid cursor; refresh")
        try:
            data = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
            if data["fingerprint"] != fingerprint or data["key"] != key:
                raise ValueError("stale cursor; refresh")
            offset = data["offset"]
            if type(offset) is not int or not 0 <= offset <= len(items):
                raise ValueError("invalid cursor")
        except (KeyError, TypeError, UnicodeError, binascii.Error, ValueError) as exc:
            raise ValueError("stale or invalid cursor; refresh") from exc
    end = min(offset + limit, len(items))
    next_cursor = None
    if end < len(items):
        next_cursor = base64.urlsafe_b64encode(
            json.dumps({"fingerprint": fingerprint, "key": key, "offset": end}).encode()
        ).decode()
    return {key: items[offset:end], "total": len(items), "next_cursor": next_cursor}


def list_question_companions(
    fluid, actor, composition_id=None, expression=None, limit=25, cursor=None, origins=None
):
    items, binding = _snapshot(fluid, actor, composition_id, expression, origins)
    return _page(items, limit, cursor, "companions", binding)


def get_question_companion(
    fluid, actor, artifact_id, composition_id=None, expression=None, origins=None
):
    items, _ = _snapshot(fluid, actor, composition_id, expression, origins)
    matches = [item for item in items if item["artifact_id"] == artifact_id]
    if len(matches) != 1:
        raise ValueError("companion unavailable")
    return matches[0]


def list_builder_questions(
    fluid,
    actor,
    composition_id=None,
    expression=None,
    limit=25,
    cursor=None,
    origins=None,
    query=None,
    target=None,
):
    if query is not None and (not isinstance(query, str) or len(query) > 512):
        raise ValueError("question filter must be at most 512 characters")
    needle = (query or "").strip().casefold()
    companions, binding = _snapshot(fluid, actor, composition_id, expression, origins, target)
    questions = []
    for companion in companions:
        identity = {
            k: companion[k]
            for k in ("origin", "artifact_id", "source", "path", "revision", "source_digest")
        }
        # The extractor already interleaves sections. Interleave documents too,
        # so the first file cannot consume the entire first page.
        rank = 0
        for question in companion["questions"]:
            if needle and not any(
                needle in question[key].casefold() for key in ("question", "minimal_answer")
            ):
                continue
            row = {**question, **identity, "row_kind": "direct_answer"}
            questions.append((rank, row))
            rank += 1
    questions.sort(key=lambda pair: (pair[0], pair[1]["origin"], pair[1]["artifact_id"]))
    questions = [row for _, row in questions]
    binding["query"] = needle
    result = _page(questions, limit, cursor, "questions", binding)
    counts = {}
    for companion in companions:
        status = companion["status"]
        counts[status] = counts.get(status, 0) + 1
    result["status_counts"] = counts
    return result
