from __future__ import annotations

import time
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
from typing import Any


class CutSearcher:
    def __init__(self, inner: Any, context: Any, union: Any) -> None:
        self._inner = inner
        self._context = context
        self._union = union

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    @property
    def union(self) -> Any:
        return self._union

    def search_context(
        self,
        knowledge_base: str,
        query: str,
        mode: str = "hybrid",
        max_results: int = 10,
        source_name: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        from pheasant.services import fluid_cut

        context, union = self._context, self._union
        limit = max(1, int(max_results or 10))
        if union.is_empty:
            return {
                "results": [],
                "query": query,
                "mode": mode,
                "workspace_scope": union.describe(),
            }
        kwargs.pop("source_names", None)
        kwargs.pop("exclude_sources", None)
        scope = _source_scope(context, union)
        payload: dict[str, Any] = {"results": []}
        if scope is not None:
            source_name_, source_names, excluded = scope
            fetch_limit = (
                fluid_cut.MAX_FETCH
                if getattr(union, "has_compiled_mask", False)
                else min(fluid_cut.MAX_FETCH, limit * fluid_cut.OVERFETCH)
            )
            payload = dict(
                self._inner.search_context(
                    context.config.knowledge_base_id,
                    query,
                    mode,
                    fetch_limit,
                    source_name_,
                    **kwargs,
                    **({"source_names": source_names} if source_names else {}),
                    **({"exclude_sources": excluded} if excluded else {}),
                )
            )
        kept = []
        for hit in payload.get("results") or []:
            tagged = union.tag(context, hit)
            if tagged is not None:
                kept.append(tagged)
        kept = _fill(context, union, query, kept, limit)
        payload["results"] = kept[:limit] if len(union.names) == 1 else _share(kept, union, limit)
        payload["workspace_scope"] = union.describe()
        return payload


def _share(results: list[dict[str, Any]], union: Any, limit: int) -> list[dict[str, Any]]:
    from pheasant.services import workspace_search

    per_kb = max(1, -(-limit // max(1, len(union.names))))
    return workspace_search.share(results, limit, per_kb)


def _source_scope(context: Any, union: Any) -> tuple | None:
    from pheasant.services import workspace_search

    names = union.retrieval_names
    if not names:
        return None
    if not union.native:
        sources = sorted({s for cut in union.cuts for s in cut.allowed_sources})
        if not sources:
            return None
        from pheasant.search.criteria import scoped_sources

        one, several = scoped_sources(None, sources)
        return one, several, None
    asked = SimpleNamespace(
        source_name=None, source_names=None, exclude_sources=None, artifacts=None
    )
    return workspace_search._scope(context, names, asked)


def _fill(
    context: Any, union: Any, query: str, kept: list[dict[str, Any]], limit: int
) -> list[dict[str, Any]]:
    if not union.cuts or not (query or "").strip():
        return kept
    per_kb = max(1, -(-limit // max(1, len(union.names))))
    seen = {(h.get("knowledge_base"), _chunk_key(h)) for h in kept}
    for cut in union.cuts:
        have = sum(1 for h in kept if h.get("knowledge_base") == cut.kb_id)
        if cut.is_empty or have >= per_kb:
            continue
        rows = None
        if len(cut.documents) > 100 or len(union.names) > 50:
            try:
                from pheasant.services import fluid_masks

                chash = fluid_masks.compile_mask(
                    context.state, cut.documents, str(getattr(cut, "revision", "1"))
                )
                rows = fluid_masks.search_with_mask(context.state, chash, query, per_kb * 2)
            except Exception:  # noqa: BLE001 - fall back to direct SQL unnest
                rows = None
        if rows is None:
            rows = exact_rows(context, cut, query, per_kb * 2)
        for row in rows:
            hit = _row_hit(cut, row)
            key = (cut.kb_id, _chunk_key(hit))
            if key in seen:
                continue
            seen.add(key)
            kept.append(hit)
            have += 1
            if have >= per_kb:
                break
    return kept


def _chunk_key(hit: dict[str, Any]) -> str:
    return str(hit.get("chunk_id") or hit.get("node_id") or hit.get("id") or "")


def exact_rows(context: Any, cut: Any, query: str, limit: int) -> list[dict[str, Any]]:
    keys = sorted(
        (str(d["id"]), str(p["source"]), str(p["path"]), str(p.get("sha256") or ""))
        for d in cut.documents
        for p in d.get("permitted_paths") or [d]
    )
    if not keys:
        return []
    words = [w for w in "".join(c if c.isalnum() else " " for c in query.lower()).split()]
    words = [w for w in words if len(w) > 2][:16]
    if not words:
        return []
    return [
        dict(r)
        for r in context.state.rows(
            "WITH allowed AS (SELECT * FROM unnest(?::text[],?::text[],?::text[],?::text[])"
            " AS m(id,source,path,digest)), q AS (SELECT to_tsquery('simple', ?) AS query)"
            " SELECT f.chunk_id,f.artifact_id,f.source_id,a.relative_path,a.sha256,"
            " f.text,f.heading_path,ts_rank_cd(f.search_vector,q.query) AS score"
            " FROM allowed m JOIN artifacts a ON a.id=m.id AND a.source_id=m.source"
            " AND a.relative_path=m.path AND a.sha256=m.digest"
            " JOIN chunks_fts f ON f.artifact_id=a.id AND f.source_id=a.source_id"
            " CROSS JOIN q WHERE f.search_vector @@ q.query"
            " ORDER BY score DESC,f.chunk_id LIMIT ?",
            (
                [k[0] for k in keys],
                [k[1] for k in keys],
                [k[2] for k in keys],
                [k[3] for k in keys],
                " | ".join(words),
                int(limit),
            ),
        )
    ]


def _row_hit(cut: Any, row: dict[str, Any]) -> dict[str, Any]:
    doc = cut.document_for(str(row["source_id"]), str(row["relative_path"])) or {}
    return {
        "kind": "chunk",
        "node_id": row["chunk_id"],
        "chunk_id": row["chunk_id"],
        "artifact_id": row["artifact_id"],
        "text": row["text"],
        "snippet": str(row["text"] or "")[:400],
        "heading_path": row.get("heading_path"),
        "score": float(row.get("score") or 0.0),
        "relative_path": row["relative_path"],
        "provenance": {
            "source_id": row["source_id"],
            "relative_path": row["relative_path"],
            "sha256": row["sha256"],
        },
        "retrieved_by": ["composition_exact"],
        "knowledge_base": cut.kb_id,
        "origin": doc.get("origin"),
        "permitted_paths": doc.get("permitted_paths") or [],
    }


def search(context: Any, request: Any) -> dict[str, Any]:
    from pheasant.services import fluid_cut, pack_coverage, retrieval

    union = fluid_cut.union_for(
        context,
        request.knowledge_base,
        request.knowledge_bases,
        bool(getattr(request, "composition_v1", False)),
    )
    if union.is_empty:
        payload: dict[str, Any] = {
            "query": request.query,
            "results": [],
            "knowledge_base": None,
        }
    else:
        scoped = replace(context, searcher=fluid_cut.CutSearcher(context.searcher, context, union))
        asked = replace(
            request,
            knowledge_base=context.config.knowledge_base_id,
            knowledge_bases=None,
            source_name=None,
            source_names=None,
            exclude_sources=None,
            artifacts=None,
            live="exclude",
            expand=retrieval.parse_expansion(request.expand),
            snapshot_id=None,
            visible_after=None,
        )
        with fluid_cut._unbound():
            payload = retrieval._search(
                scoped,
                replace(asked, expand=None),
                context.config.knowledge_base_id,
                None,
            )
        payload = dict(payload)
        payload.pop("workspace_scope", None)
    fluid_cut.verify_union(context, union)
    single = union.names[0] if len(union.names) == 1 else None
    payload["knowledge_base"] = single
    pack_coverage.attach(payload, pack_coverage.for_union(context, union))
    payload["workspace"] = {
        **union.describe(),
        "counts": {
            name: sum(1 for h in payload.get("results") or [] if h.get("knowledge_base") == name)
            for name in union.names
        },
    }
    return payload


def search_batch(context: Any, request: Any, queries: tuple[str, ...]) -> dict[str, Any]:
    from pheasant.services import retrieval

    started = time.perf_counter()
    criteria = request.criteria
    answered: dict[str, dict[str, Any]] = {}
    for query in queries:
        if query not in answered:
            answered[query] = search(context, replace(criteria, query=query, expand=None))
    searches = [answered[q] for q in queries]
    merged = retrieval._merge_batch(searches)
    payload: dict[str, Any] = {
        "knowledge_base": searches[0].get("knowledge_base") if searches else None,
        "queries": list(queries),
        "results": merged,
        "counts": {
            "queries": len(queries),
            "distinct_queries": len(answered),
            "results": len(merged),
        },
        "workspace": searches[0].get("workspace") if searches else None,
        "elapsed_ms": (time.perf_counter() - started) * 1000.0,
    }
    if searches and searches[0].get("coverage"):
        payload["coverage"] = searches[0]["coverage"]
    if request.per_query:
        payload["searches"] = [{"query": q, **searches[i]} for i, q in enumerate(queries)]
    return payload


def documents(context: Any, cut: Any, request: Any) -> dict[str, Any]:
    from pheasant.services import inventory
    from pheasant.services.errors import InvalidRequest, SourceNotFound

    if request.order not in inventory.ORDERS:
        raise InvalidRequest(
            f"order must be one of {', '.join(inventory.ORDERS)}; got {request.order!r}"
        )
    limit = max(1, min(int(request.limit), inventory.MAX_DOCUMENTS))
    offset = max(0, int(request.offset))
    if request.source_name and request.source_name not in cut.allowed_sources:
        raise SourceNotFound(request.source_name)
    rows = artifact_rows(context, cut)
    extensions = inventory.normalize_extensions(request.extensions)
    needle = (request.path_contains or "").strip().lower()
    kept = [
        r
        for r in rows
        if (not request.source_name or r["source_id"] == request.source_name)
        and (not extensions or any(str(r["relative_path"]).lower().endswith(e) for e in extensions))
        and (not needle or needle in str(r["relative_path"]).lower())
    ]
    if request.order == "path":
        kept.sort(key=lambda r: (str(r["source_id"]), str(r["relative_path"])))
    else:
        kept.sort(key=lambda r: str(r.get("last_indexed_at") or ""), reverse=True)
    page = kept[offset : offset + limit]
    listed = []
    for row in page:
        entry = inventory.document_row(row)
        doc = cut.document_for(str(row["source_id"]), str(row["relative_path"])) or {}
        entry["origin"] = doc.get("origin")
        listed.append(entry)
    return {
        "knowledge_base": cut.kb_id,
        "documents": listed,
        "total": len(kept),
        "pagination": {
            "limit": limit,
            "offset": offset,
            "returned": len(listed),
            "has_more": offset + len(listed) < len(kept),
        },
        "filters": {
            "source_name": request.source_name,
            "extensions": extensions,
            "path_contains": needle or None,
            "order": request.order,
        },
        "workspace_scope": cut.describe(),
    }


def overview(context: Any, cut: Any) -> dict[str, Any]:
    from pheasant.services import inventory

    rows = artifact_rows(context, cut)
    per_source: Counter[str] = Counter()
    size: Counter[str] = Counter()
    latest: dict[str, str] = {}
    extensions: Counter[str] = Counter()
    for row in rows:
        source = str(row["source_id"])
        per_source[source] += 1
        size[source] += int(row.get("size_bytes") or 0)
        indexed = row.get("last_indexed_at")
        if indexed and str(indexed) > latest.get(source, ""):
            latest[source] = str(indexed)
        extensions[inventory.extension_of(row["relative_path"])] += 1
    common = sorted(extensions.items(), key=lambda item: (-item[1], item[0]))
    from pheasant.services import fluid_cut, portability

    return {
        "knowledge_base": cut.kb_id,
        "name": cut.kb_id,
        "portability": portability.describe_cut(context, cut),
        "kind": "composed" if cut.kind == "composition" else cut.kind,
        "origins": list(cut.origins),
        "selectors": fluid_cut.selectors(cut),
        "file_count": len(rows),
        "revision": cut.revision,
        "digest": cut.digest,
        "description": "Composed knowledge base: a saved selection over "
        + ", ".join(cut.origins or ("no origins",)),
        "sources": [
            {
                "name": name,
                "type": None,
                "enabled": True,
                "status": "referenced",
                "health_percent": None,
                "last_indexed_at": latest.get(name),
                "documents": count,
                "size_bytes": size.get(name, 0),
            }
            for name, count in sorted(per_source.items())
        ],
        "totals": {
            "sources": len(per_source),
            "documents": len(rows),
            "size_bytes": sum(size.values()),
        },
        "by_extension": [{"extension": e, "documents": n} for e, n in common],
        "last_indexed_at": max(latest.values(), default=None),
        "workspace_scope": cut.describe(),
    }


def page_overview(context: Any, cut: Any) -> dict[str, Any]:
    ids = sorted(cut.allowed_artifacts)
    kb_id = context.config.knowledge_base_id
    chunks = context.state.rows(
        "SELECT COUNT(*) AS n FROM chunks WHERE artifact_id = ANY(?::text[])", (ids,)
    )
    types = context.state.rows(
        "SELECT type, COUNT(*) AS n FROM graph_nodes WHERE kb_id=? "
        "AND (artifact_id = ANY(?::text[]) OR node_id = ANY(?::text[])) GROUP BY type",
        (kb_id, ids, ids),
    )
    counts = {str(r["type"]): int(r["n"]) for r in types if r["type"] is not None}
    return {
        "knowledge_base": cut.kb_id,
        "name": cut.kb_id,
        "kind": "composed",
        "description": "Built from " + ", ".join(cut.origins or ("no knowledge bases",)),
        "source_count": len(cut.allowed_sources),
        "indexed_artifacts": len(ids),
        "chunk_count": int(chunks[0]["n"]) if chunks else 0,
        "node_counts": counts,
        "total_nodes": sum(counts.values()),
        "has_content": bool(ids),
    }


def sources(context: Any, cut: Any, **filters: Any) -> list[dict[str, Any]]:
    from pheasant.registry.source_registry import SourceRegistry

    registry = SourceRegistry(context.config, context.state)
    wanted = cut.allowed_sources
    found: list[dict[str, Any]] = []
    for origin in cut.origins:
        for row in registry.list_sources(knowledge_base=origin, limit=10_000, **filters):
            if row.get("name") in wanted:
                found.append({**row, "origin": origin, "composed_into": cut.kb_id})
    if cut.storage:
        for row in registry.list_sources(knowledge_base=cut.storage, limit=10_000, **filters):
            found.append({**row, "origin": None, "composed_into": cut.kb_id, "owned": True})
    return sorted(found, key=lambda row: str(row.get("name")))


def browse(context: Any, cut: Any, request: Any) -> dict[str, Any]:
    from pheasant.services import source_browser
    from pheasant.services.errors import InvalidRequest, SourceNotFound

    limit = max(1, min(int(request.limit), source_browser.MAX_FILES))
    offset = max(0, int(request.offset))
    rows = artifact_rows(context, cut)
    wanted = source_browser.clean_directory(request.path)
    if not request.source_name:
        if wanted:
            raise InvalidRequest("path needs a source_name: a folder lives inside one source")
        counts = Counter(str(r["source_id"]) for r in rows)
        directories = [
            {"name": name, "path": "", "source": name, "documents": count}
            for name, count in sorted(counts.items())
        ]
        return {
            "knowledge_base": cut.kb_id,
            "source": None,
            "path": "",
            "parent": None,
            "breadcrumbs": [],
            "directories": directories,
            "files": [],
            "totals": {"directories": len(directories), "files": 0, "documents": len(rows)},
            "page": {"offset": 0, "limit": limit, "returned": 0, "has_more": False},
            "workspace_scope": cut.describe(),
        }
    source = request.source_name
    if source not in cut.allowed_sources:
        raise SourceNotFound(source)
    prefix = f"{wanted}/" if wanted else ""
    folders: Counter[str] = Counter()
    here: list[str] = []
    for row in rows:
        relative = str(row["relative_path"] or "")
        if str(row["source_id"]) != source or not relative.startswith(prefix):
            continue
        rest = relative[len(prefix) :]
        if "/" in rest:
            folders[rest.split("/", 1)[0]] += 1
        else:
            here.append(str(row["id"]))
    if wanted and not folders and not here:
        raise InvalidRequest(f"No folder {wanted!r} in source {source!r}")
    directories = [
        {"name": name, "path": prefix + name, "source": source, "documents": count}
        for name, count in sorted(folders.items())
    ]
    page = source_browser._file_rows(context, here)
    page.sort(key=lambda f: str(f["path"]))
    files = page[offset : offset + limit]
    return {
        "knowledge_base": cut.kb_id,
        "source": source,
        "path": wanted,
        "parent": source_browser._parent(wanted),
        "breadcrumbs": source_browser._breadcrumbs(source, wanted),
        "directories": directories,
        "files": files,
        "totals": {
            "directories": len(directories),
            "files": len(page),
            "documents": sum(folders.values()) + len(here),
        },
        "page": {
            "offset": offset,
            "limit": limit,
            "returned": len(files),
            "has_more": offset + len(files) < len(page),
        },
        "workspace_scope": cut.describe(),
    }


def taxonomy(cut: Any, outline: Any, source: str | None, path: str | None) -> dict[str, Any]:
    documents: list[dict[str, Any]] = []
    truncated = False
    names = sorted(cut.allowed_sources) if not source else [source]
    for name in names:
        if name not in cut.allowed_sources:
            continue
        found = outline(name, path)
        truncated = truncated or bool(found.get("truncated"))
        for doc in found.get("documents") or []:
            if cut.document_for(name, str(doc.get("relative_path") or "")):
                documents.append({**doc, "source": name})
    return {
        "documents": documents,
        "heading_count": sum(int(d.get("heading_count") or 0) for d in documents),
        "issue_count": sum(len(d.get("issues") or []) for d in documents),
        "truncated": truncated,
        "workspace_scope": cut.describe(),
    }


def scope_of(context: Any, knowledge_base: str | None) -> tuple[str, Any]:
    cut = cut_for(context, knowledge_base)
    if cut is not None:
        return cut.kb_id, cut
    return context.knowledge_base(knowledge_base), None


def require_source(context: Any, kb_id: str, cut: Any, name: str) -> str:
    from pheasant.services import kb_scope
    from pheasant.services.errors import SourceNotFound

    if cut is None:
        return kb_scope.require_source(context, kb_id, name)
    if name not in cut.allowed_sources:
        raise SourceNotFound(name)
    return name


def keep(cut: Any, rows: Any) -> list[Any]:
    if cut is None:
        return list(rows)
    return [r for r in rows if cut.document_for(str(r["source_id"]), str(r["relative_path"]))]


def origin_of(cut: Any, source: str) -> str | None:
    for doc in cut.documents:
        for path in doc.get("permitted_paths") or [doc]:
            if str(path["source"]) == source:
                return str(doc["origin"])
    return None


def artifact_rows(context: Any, cut: Any) -> list[dict[str, Any]]:
    ids = sorted(cut.allowed_artifacts)
    if not ids:
        return []
    rows = context.state.rows(
        "SELECT a.id, a.source_id, a.relative_path, a.type, a.size_bytes, a.last_indexed_at, "
        "a.sha256 FROM artifacts a WHERE a.id = ANY(?::text[])",
        (ids,),
    )
    return [dict(r) for r in rows if cut.document_for(str(r["source_id"]), str(r["relative_path"]))]


def cut_for(context: Any, knowledge_base: str | None) -> Any:
    from pheasant.services import fluid_cut, kb_scope

    if not fluid_cut.involves_virtual(context, knowledge_base, None):
        return None
    return fluid_cut.resolve(context, (knowledge_base or "").strip() or kb_scope.requested() or "")


def outlined(context: Any, outline: Any, source: str | None, path: str | None) -> dict[str, Any]:
    from pheasant.services import fluid_cut

    cut = fluid_cut.cut_for(context, None)
    return outline(source, path) if cut is None else taxonomy(cut, outline, source, path)
