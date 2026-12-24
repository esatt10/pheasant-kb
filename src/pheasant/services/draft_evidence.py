from __future__ import annotations

import contextvars
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from pheasant.drafts.document import passage_hash
from pheasant.services import ServiceContext, kb_scope, served_evidence

PASSAGE_CHARS = 4000
PER_SECTION = 6
SEARCHES = 4


def _identities(
    context: ServiceContext, principal: str | None, groups: list[str] | None = None
) -> set[str] | None:
    from pheasant.security.acl import expand_principal
    from pheasant.security.identity import effective_principal

    return expand_principal(effective_principal(principal), groups, context.config.security.groups)


def _acl_rows(context: ServiceContext, source: Any, path: Any) -> list[Any]:
    with kb_scope.beside_storage():
        return context.state.rows(
            "SELECT acl FROM artifacts WHERE source_id=? AND relative_path=? LIMIT 1",
            (source, path),
        )


def readable_by(
    context: ServiceContext, principal: str | None, groups: list[str] | None = None
) -> Callable[[dict[str, Any]], bool]:
    from pheasant.security.acl import is_allowed

    security = context.config.security
    if not security.acl_enforced:
        return lambda source: True
    identities = _identities(context, principal, groups)
    known: dict[tuple[str, str], bool] = {}

    def allowed(source: dict[str, Any]) -> bool:
        if served_evidence.is_served(source):
            return True
        key = (str(source.get("source") or ""), str(source.get("path") or ""))
        if key not in known:
            rows = _acl_rows(context, *key)
            known[key] = not rows or is_allowed(
                rows[0]["acl"],
                identities,
                default_public=security.default_visibility == "public",
            )
        return known[key]

    return allowed


def _shareable(acl_json: str | None, scope: str) -> bool:
    acl = json.loads(acl_json) if acl_json else None
    return scope != "org" or not acl or bool(acl.get("public"))


def shared_with_all(context: ServiceContext, scope: str) -> Callable[[dict[str, Any]], bool]:
    def allowed(source: dict[str, Any]) -> bool:
        if served_evidence.is_served(source):
            return True
        rows = _acl_rows(context, source.get("source"), source.get("path"))
        return not rows or _shareable(rows[0]["acl"], scope)

    return allowed


def _stored_chunks(context: ServiceContext, chunk_ids: list[str]) -> dict[str, dict[str, Any]]:
    if not chunk_ids:
        return {}
    marks = ",".join("?" for _ in chunk_ids)
    rows = context.state.rows(
        "SELECT c.id, c.text, c.heading_path, c.start_line, c.end_line, c.page_start, "
        "a.source_id, a.relative_path, a.sha256, a.acl FROM chunks c "
        f"JOIN artifacts a ON a.id=c.artifact_id WHERE c.id IN ({marks})",
        tuple(chunk_ids),
    )
    return {str(row["id"]): dict(row) for row in rows}


def _from_hits(
    context: ServiceContext, hits: list[dict[str, Any]], scope: str, *, fresh: bool = True
) -> tuple[list[dict[str, Any]], int]:
    wanted: list[tuple[dict[str, Any], str | None, str]] = []
    for hit in hits:
        chunks = hit.get("chunks") or []
        first = chunks[0] if chunks else {}
        chunk_id = hit.get("chunk_id") or first.get("chunk_id") or first.get("id")
        preview = str(first.get("text_preview") or hit.get("snippet") or hit.get("summary") or "")
        wanted.append((hit, str(chunk_id) if chunk_id else None, preview))
    held = _stored_chunks(context, [chunk for _hit, chunk, _text in wanted if chunk])
    passages: list[dict[str, Any]] = []
    withheld = 0
    seen: set[str] = set()
    for hit, chunk_id, preview in wanted:
        row = held.get(chunk_id or "")
        if row is not None and not _shareable(row["acl"], scope):
            withheld += 1
            continue
        text = str(row["text"] if row else preview).strip()[:PASSAGE_CHARS]
        if served_evidence.is_served(hit):
            if scope == "org" and served_evidence.personal(context, str(hit["knowledge_base"])):
                withheld += 1
            elif text and passage_hash(text) not in seen:
                seen.add(passage_hash(text))
                passages.append(served_evidence.draft_source(context, hit, text, fresh=fresh))
            continue
        source = str((row or {}).get("source_id") or hit.get("source_id") or "")
        path = str((row or {}).get("relative_path") or hit.get("relative_path") or "")
        if not text or not (source and path):
            continue
        digest = passage_hash(text)
        if digest in seen:
            continue
        seen.add(digest)
        entry: dict[str, Any] = {
            "source": source,
            "path": path,
            "section": str((row or {}).get("heading_path") or hit.get("heading_path") or "")
            or None,
            "chunk_id": chunk_id,
            "document_sha": (row or {}).get("sha256"),
            "text": text,
            "hash": digest,
            "status": "current",
            "availability": "captured",
        }
        for key in ("start_line", "end_line", "page_start"):
            if row and row.get(key) is not None:
                entry[key] = row[key]
        if hit.get("url"):
            entry["url"] = hit["url"]
        passages.append(entry)
    return passages, withheld


def gather(
    context: ServiceContext,
    query: str,
    *,
    knowledge_base: str,
    principal: str | None,
    groups: list[str] | None = None,
    scope: str = "org",
    limit: int = PER_SECTION,
    within: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    if not query.strip():
        return [], 0
    from pheasant.services import retrieval

    composed = kb_scope.storing() is not None
    with kb_scope.beside_storage():
        found = retrieval.search(
            context,
            retrieval.SearchRequest(
                query=query[:600],
                knowledge_base=knowledge_base,
                max_results=limit + 2,
                principal=principal,
                principal_groups=groups,
                artifacts="exclude",
                composition_v1=composed,
                **(within or {}),
            ),
        )
        passages, withheld = _from_hits(context, found.get("results") or [], scope)
    return passages[:limit], withheld


def gather_many(
    context: ServiceContext, queries: list[str], **options: Any
) -> list[tuple[list[dict[str, Any]], int]]:
    if len(queries) < 2:
        return [gather(context, query, **options) for query in queries]
    with ThreadPoolExecutor(max_workers=SEARCHES) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, gather, context, query, **options)
            for query in queries
        ]
        return [future.result() for future in futures]


def from_answer(
    context: ServiceContext,
    answer: dict[str, Any],
    *,
    principal: str | None,
    groups: list[str] | None = None,
    scope: str = "org",
) -> list[dict[str, Any]]:
    quoted = [c for c in answer.get("citations") or [] if served_evidence.is_served(c)]
    quotes, _withheld = _from_hits(context, quoted, scope, fresh=False)
    if kb_scope.storing():
        return quotes
    hits = [
        {
            "chunk_id": citation.get("chunk_id"),
            "source_id": citation.get("source_id") or citation.get("source"),
            "relative_path": citation.get("relative_path") or citation.get("path"),
            "heading_path": citation.get("heading_path") or citation.get("section"),
            "url": citation.get("url"),
        }
        for citation in answer.get("citations") or []
        if isinstance(citation, dict) and citation.get("chunk_id") and not citation.get("memory")
    ]
    from pheasant.services.artifacts import is_artifacts_source

    hits = [hit for hit in hits if not is_artifacts_source(hit["source_id"])]
    passages, _withheld = _from_hits(context, hits, scope)
    allowed = readable_by(context, principal, groups)
    kb_id = context.knowledge_base()
    configured = context.config.knowledge_base_id
    return quotes + [
        passage
        for passage in passages
        if allowed(passage) and kb_scope.owns(context.state, kb_id, passage["source"], configured)
    ]


def add_sources(document: dict[str, Any], passages: list[dict[str, Any]]) -> list[int]:
    sources = document.setdefault("sources", [])
    known = {(s["source"], s["path"], s["hash"]): s for s in sources}
    numbers: list[int] = []
    for passage in passages:
        key = (passage["source"], passage["path"], passage["hash"])
        held = known.get(key)
        if held is None:
            held = {"index": max((int(s["index"]) for s in sources), default=0) + 1, **passage}
            sources.append(held)
            known[key] = held
        if held["index"] not in numbers:
            numbers.append(held["index"])
    return numbers
