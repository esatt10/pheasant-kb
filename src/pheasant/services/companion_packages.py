"""A supplemental discovery lane for authorized, saved Builder compositions."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from contextvars import copy_context
from typing import Any

from pheasant.companion_rules import valid_span
from pheasant.persistence import question_companions
from pheasant.services import fluid_search

_SLOTS = threading.BoundedSemaphore(2)
_STOP = frozenset("a an the what which of is does for to and how are do in on".split())


def live_navigation(payload: dict, kb: str) -> dict:
    """Derive request-only navigation from delivered live bytes, never tool schemas."""
    if kb not in os.getenv("PHEASANT_LIVE_QUESTION_KBS", "").split(",") or not kb:
        return payload
    from pheasant.companion_rules import generate

    links = []
    for hit in payload.get("results", [])[:8]:
        if hit.get("origin") != "live" or hit.get("stored") is not False:
            continue
        provider = hit.get("source_id")
        item = hit.get("item_id")
        fetched = (hit.get("provenance") or {}).get("retrieved_at")
        if not provider or not item or not fetched:
            continue
        for chunk in (hit.get("chunks") or [])[:1]:
            text = chunk.get("text_preview")
            if not isinstance(text, str) or not chunk.get("chunk_id") or len(text) > 16384:
                continue
            revision = hashlib.sha256(text.encode()).hexdigest()
            _, rows = generate(
                hit["node_id"],
                revision,
                "live.txt",
                [{"chunk_id": chunk["chunk_id"], "text": text}],
            )
            for row in rows[:3]:
                links.append(
                    {
                        "question": row["question"],
                        "provider": provider,
                        "item_id": item,
                        "fetched_at": fetched,
                        "ttl_seconds": 0,
                        "state": "ephemeral",
                        "evidence": row["evidence"],
                    }
                )
    return {**payload, "live_questions": links} if links else payload


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[\w]+(?:[.-][\w]+)*|[<>]=?|%", text.casefold())) - _STOP


def relevance(query: str, passage: str) -> float:
    """Only score source bytes. Require all qualifiers, identifiers and quantities."""
    terms, source = _tokens(query), _tokens(passage)
    if not terms or ({"not", "never", "no", "without"} & terms) != (
        {"not", "never", "no", "without"} & source
    ):
        return 0
    normalized = {"default" if word == "defaults" else word for word in source}
    required = {"default" if word == "defaults" else word for word in terms}
    if "default" in required:
        required.discard("value")
    if not required <= normalized:
        return 0
    return len(required) / max(len(normalized), 1)


def _key(row):
    return (row["origin"], row["source_id"], row["artifact_id"], row["sha256"])


def packages(rows: list[dict], path: str) -> list[dict]:
    groups: dict[tuple, dict] = {}
    seen = set()
    for row in rows:
        key = _key(row)
        pointer = (*key, row["chunk_id"])
        if pointer in seen:
            continue
        seen.add(pointer)
        package = groups.setdefault(
            key,
            {
                "package_id": "pkg_" + hashlib.sha256(json.dumps(key).encode()).hexdigest(),
                "origin": key[0],
                "source": key[1],
                "artifact_id": key[2],
                "revision": key[3],
                "path": row["path"],
                "discovery_path": path,
                "passages": [],
            },
        )
        if len(package["passages"]) < 3:
            package["passages"].append(
                {
                    k: row[k]
                    for k in (
                        "chunk_id",
                        "text",
                        "heading_path",
                        "question_id",
                        "evidence_revision",
                        "locator",
                    )
                    if k in row
                }
            )
    return list(groups.values())


def _routes(fluid, actor, composition_id, query, allowed, budget, deadline):
    def visible():
        docs = fluid.explain(actor, composition_id)["documents"][composition_id]
        return {
            (d["id"], p["source"], p["path"], p["sha256"]): d["origin"]
            for d in docs
            if d["origin"] in allowed
            for p in d.get("permitted_paths", [d])
            if p.get("sha256")
        }

    scope = visible()
    terms = sorted(_tokens(query))
    if not scope or not terms or len(terms) > 32 or time.monotonic() >= deadline:
        return []
    # Never build a tsquery from raw user punctuation.
    tokens = sorted(set(re.findall(r"\w+", " ".join(terms))))
    if not tokens:
        return []
    keys = list(scope)
    hits = fluid.state.rows(
        """WITH permitted AS (
          SELECT * FROM unnest(?::text[],?::text[],?::text[],?::text[]) AS m(id,src,path,digest)
        ), terms AS (SELECT to_tsquery('simple',?) AS q), nominated AS (
        SELECT DISTINCT ON (r.chunk_id) r.chunk_id,a.id AS artifact_id,
               a.relative_path AS path,a.source_id,a.sha256,r.question_id,r.revision,
               ts_rank_cd(r.search_vector,terms.q) AS match_score
          FROM permitted m JOIN artifacts a ON (a.id,a.source_id,a.relative_path,a.sha256)
           = (m.id,m.src,m.path,m.digest)
          JOIN question_routes r ON r.artifact_id=a.id
          JOIN question_companions qc ON qc.artifact_id=r.artifact_id
            AND qc.content_hash=a.sha256 AND qc.revision=r.revision
          CROSS JOIN terms WHERE r.search_vector @@ terms.q
         ORDER BY r.chunk_id,match_score DESC,r.question_id
        ), bounded AS (
          SELECT * FROM nominated ORDER BY match_score DESC,chunk_id LIMIT ?
        )
        SELECT b.*,c.text FROM bounded b
          JOIN chunks c ON c.id=b.chunk_id AND c.artifact_id=b.artifact_id
            AND c.source_id=b.source_id
          JOIN chunks_fts f ON f.chunk_id=c.id AND f.artifact_id=b.artifact_id""",
        (*([key[i] for key in keys] for i in range(4)), " | ".join(tokens), budget),
    )
    if not hits or time.monotonic() >= deadline:
        return []
    ids = sorted({r["artifact_id"] for r in hits})
    current = question_companions.list_current(fluid.state, ids)
    found = []
    for hit in hits:
        row = dict(hit)
        record = current.get(row["artifact_id"])
        if not record or record["revision"] != row["revision"]:
            continue
        for question in record["questions"]:
            if question["id"] != row["question_id"] or len(question["evidence"]) != 1:
                continue
            evidence = question["evidence"][0]
            if evidence["chunk_id"] != row["chunk_id"] or not valid_span(evidence, row["text"]):
                continue
            loc = evidence["locator"]
            excerpt = row["text"].encode()[loc["start"] : loc["end"]].decode()
            score = relevance(query, excerpt)
            if score:
                key = (row["artifact_id"], row["source_id"], row["path"], row["sha256"])
                found.append(
                    {
                        **row,
                        "origin": scope[key],
                        "locator": loc,
                        "text": excerpt,
                        "evidence_revision": question["evidence_revision"],
                        "score": score,
                    }
                )
    if (
        time.monotonic() >= deadline
        or visible() != scope
        or (current != question_companions.list_current(fluid.state, ids))
    ):
        return []
    return sorted(found, key=lambda row: (-row["score"], row["chunk_id"]))


def search(
    fluid: Any,
    actor: str,
    composition_id: str,
    query: str,
    limit: int,
    origins: set[str] | None = None,
) -> dict:
    allowed = set(os.getenv("PHEASANT_QUESTION_SEARCH_KBS", "").split(",")) - {""}
    if origins is not None:
        allowed &= origins
    output: list[dict] = []
    done = threading.Event()
    try:
        budget = min(8, max(0, int(os.getenv("PHEASANT_QUESTION_FANOUT", "8"))))
        seconds = min(1.0, max(0, int(os.getenv("PHEASANT_QUESTION_TIMEOUT_MS", "120")) / 1000))
    except ValueError:
        budget, seconds = 0, 0
    deadline = time.monotonic() + seconds

    def discover():
        try:
            output.extend(_routes(fluid, actor, composition_id, query, allowed, budget, deadline))
        except Exception:  # An optional lane cannot fail baseline retrieval.
            output.clear()
        finally:
            done.set()
            _SLOTS.release()

    enabled = bool(allowed and budget and seconds and len(query) <= 512 and _SLOTS.acquire(False))
    if enabled:
        try:
            threading.Thread(target=copy_context().run, args=(discover,), daemon=True).start()
        except RuntimeError:
            _SLOTS.release()
            enabled = False
    result = fluid_search.search(
        fluid, actor, composition_id, query, limit, origins=origins, record_receipt=False
    )
    direct = packages(result["results"], "direct")
    supplemental = []
    if enabled and done.wait(max(0, deadline - time.monotonic())) and time.monotonic() <= deadline:
        direct_ids = {p["package_id"]: p for p in direct}
        for item in packages(output, "via_question"):
            match = direct_ids.get(item["package_id"])
            if match is None:
                supplemental.append(item)
            else:
                match["discovery_path"] = "both"
                match["question_passages"] = item["passages"]
    return {**result, "packages": direct, "also_found_via_questions": supplemental}
