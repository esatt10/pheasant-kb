"""One search across several knowledge bases, without one search per knowledge base.

The knowledge bases of a region share its index (pooled ones are rows, not
stacks), so a search across them is *one* retrieval over the union of their
sources -- not a fan-out that would cost each question once per knowledge base
and hold a request slot for all of them. Two things keep it fair and bounded:

* **A share per knowledge base.** Results are taken in rank order with each
  knowledge base held to ``ceil(max_results / n)`` at first, then any room
  left is filled in rank order. A large knowledge base cannot crowd a small
  one's best hit out of the page, and a question only one of them can answer
  still gets a full page from it.
* **A bounded over-fetch.** The arms fetch ``max_results`` times the number of
  knowledge bases (at most :data:`FETCH_FACTOR`), capped at :data:`MAX_FETCH`,
  so the cost of a workspace search grows with the page asked for, not with
  how many knowledge bases the caller can see.

Every hit carries the ``knowledge_base`` it came from, and the payload a
``workspace`` block saying which were searched and how many each contributed.

Reached by ``knowledge_bases`` on a search request (``["*"]`` for every one the
caller can see) and by the MCP workspace URL (``/mcp/workspace``), whose
search tools search across when a call names no knowledge base
(``services.kb_scope.searching_across``). A router that picks knowledge bases
per question would sit in front of this and narrow the list.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from pheasant.services import ServiceContext, kb_scope

#: Every knowledge base the caller can see.
ALL = "*"
#: How many times the page the arms fetch, at most, before the share is applied.
FETCH_FACTOR = 3
#: The most hits one workspace search asks the arms for.
MAX_FETCH = 100
#: The most knowledge bases one search may span.
MAX_KNOWLEDGE_BASES = 50


def wanted(request: Any) -> tuple[str, ...] | None:
    """The knowledge bases a search asks to span, or None for an ordinary search.

    ``knowledge_bases`` on the request, else the workspace URL's binding when
    the call names no single knowledge base.
    """

    if request.knowledge_bases is not None:
        return tuple(request.knowledge_bases)
    if request.knowledge_base:
        return None
    return kb_scope.across()


def visible(context: ServiceContext) -> list[str]:
    """The active knowledge bases the caller can see, the configured one first."""

    configured = context.config.knowledge_base_id
    rows = context.state.rows(
        "SELECT l.kb_id, l.status, l.visibility, l.owner FROM knowledge_base_lifecycle l "
        "ORDER BY l.kb_id"
    )
    found = [configured]
    for raw in rows:
        row = dict(raw)
        name = str(row.get("kb_id") or "")
        if not name or name == configured or row.get("status") != "active":
            continue
        if kb_scope.visible(row, context.state, context.config):
            found.append(name)
    return found


def knowledge_bases(context: ServiceContext, wanted: list[str] | tuple[str, ...]) -> list[str]:
    """The knowledge bases a request names, checked; every visible one for ``*`` or none."""

    from pheasant.services.errors import InvalidRequest, UnknownKnowledgeBase

    seen = visible(context)
    names: list[str] = []
    for name in wanted or ():
        name = str(name or "").strip()
        if name == context.config.knowledge_base_alias:
            name = context.config.knowledge_base_id
        if name == ALL:
            names.extend(kb for kb in seen if kb not in names)
        elif name and name not in names:
            if name not in seen:
                raise UnknownKnowledgeBase(name)
            names.append(name)
    names = names or list(seen)
    if len(names) > MAX_KNOWLEDGE_BASES:
        raise InvalidRequest(
            f"A search spans at most {MAX_KNOWLEDGE_BASES} knowledge bases; "
            f"name fewer than {len(names)}."
        )
    return names


def _scope(context: ServiceContext, names: list[str], request: Any) -> tuple:
    """``source_names`` and ``exclude_sources`` covering exactly ``names``."""

    from pheasant.search.criteria import scoped_sources

    state = context.state
    configured = context.config.knowledge_base_id
    excluded = list(request.exclude_sources or [])
    if configured in names:
        # Everything but the pooled knowledge bases left out of the search.
        left_out = [
            source
            for source in kb_scope.foreign_sources(state, configured)
            if kb_scope.owner_of(source, configured) not in names
        ]
        excluded = list(dict.fromkeys([*excluded, *left_out]))
        source_name, source_names = scoped_sources(request.source_name, request.source_names)
    else:
        own = [source for kb in names for source in kb_scope.sources_of(state, kb, configured)]
        asked = [n for n in [request.source_name, *(request.source_names or [])] if n]
        wanted = [n for n in asked if n in own] if asked else own
        source_name, source_names = scoped_sources(None, wanted or [kb_scope.NOTHING])
    return _artifacts(context, names, request, source_name, source_names, excluded)


def _artifacts(context, names, request, source_name, source_names, excluded) -> tuple:
    """The artifacts toggle over every searched knowledge base's own artifacts source."""

    from pheasant.services.artifact_scope import artifacts_mode, scope_in

    mode = artifacts_mode(request.artifacts)
    if mode == "exclude":
        for kb in names:
            _, _, excluded = scope_in(context, kb, "exclude", None, None, excluded)
    elif mode == "only":
        named: list[str] = []
        for kb in names:
            one, several, _ = scope_in(
                context, kb, "only", request.source_name, request.source_names
            )
            named.extend(name for name in [one, *(several or [])] if name)
        from pheasant.search.criteria import scoped_sources

        source_name, source_names = scoped_sources(None, list(dict.fromkeys(named)))
    return source_name, source_names, excluded or None


def share(results: list[dict[str, Any]], limit: int, per_kb: int) -> list[dict[str, Any]]:
    """``limit`` hits in rank order, each knowledge base held to ``per_kb`` at
    first, the room left filled in rank order."""

    kept: list[int] = []
    taken: dict[str, int] = {}
    for index, hit in enumerate(results):
        kb = str(hit.get("knowledge_base") or "")
        if taken.get(kb, 0) < per_kb:
            kept.append(index)
            taken[kb] = taken.get(kb, 0) + 1
            if len(kept) == limit:
                break
    if len(kept) < limit:
        chosen = set(kept)
        for index in range(len(results)):
            if index not in chosen:
                kept.append(index)
                if len(kept) == limit:
                    break
    return [results[index] for index in sorted(kept)]


def search(context: ServiceContext, request: Any, names: list[str]) -> dict[str, Any]:
    """One retrieval across ``names``; see the module docstring."""

    from pheasant.search.criteria import source_of
    from pheasant.search.vector_resident import reading_at_least
    from pheasant.services import retrieval, visibility
    from pheasant.services.errors import SourceNotFound

    configured = context.config.knowledge_base_id
    floor = None
    if request.visible_after:
        token = visibility.parse(request.visible_after)
        owner = kb_scope.owner_of(token.source_id, configured)
        if owner not in names:
            raise SourceNotFound(token.source_id)
        floor = visibility.search_floor(context, token, owner)
    limit = max(1, int(request.max_results or 10))
    per_kb = max(1, -(-limit // len(names)))
    fetch = min(MAX_FETCH, max(limit, limit * min(len(names), FETCH_FACTOR)))
    source_name, source_names, excluded = _scope(context, names, request)
    # Live sources belong to one knowledge base each; asking every one of
    # them per workspace question is the cost this search exists to bound.
    asked = replace(
        request,
        knowledge_base=configured,
        knowledge_bases=None,
        max_results=fetch,
        source_name=source_name,
        source_names=source_names,
        exclude_sources=excluded,
        artifacts=None,
        live="exclude",
        expand=retrieval.parse_expansion(request.expand),
    )
    snapshot = retrieval._require_snapshot(context, request.snapshot_id)
    from pheasant.telemetry import usage as metering

    with metering.METER.timed(metering.SEARCH), reading_at_least(floor):
        payload = retrieval._search(context, replace(asked, expand=None), configured, snapshot)
    results = []
    for hit in payload.get("results") or []:
        hit = dict(hit)
        hit["knowledge_base"] = kb_scope.owner_of(str(source_of(hit) or ""), configured)
        results.append(hit)
    results = share(results, limit, per_kb)
    if asked.expand is not None:
        results, payload["expansion"] = retrieval._expand(context, asked, results)
    payload["results"] = results
    payload["knowledge_base"] = None
    payload["workspace"] = {
        "knowledge_bases": names,
        "per_knowledge_base": per_kb,
        "fetched": fetch,
        **_counts(results, names),
    }
    return payload


def run(context: ServiceContext, request: Any) -> dict[str, Any]:
    from pheasant.services import models

    models.follow(context)
    return search(context, request, knowledge_bases(context, wanted(request) or ()))


def run_batch(context: ServiceContext, request: Any, queries: tuple[str, ...]) -> dict[str, Any]:
    """`retrieval.search_batch` across knowledge bases: one workspace search per
    distinct query, merged by rank, expanded once."""

    import time

    from pheasant.services import models, retrieval

    models.follow(context)
    started = time.perf_counter()
    criteria = request.criteria
    names = knowledge_bases(context, wanted(criteria) or ())
    answered: dict[str, dict[str, Any]] = {}
    for query in queries:
        if query not in answered:
            answered[query] = search(context, replace(criteria, query=query, expand=None), names)
    searches = [answered[query] for query in queries]
    merged = retrieval._merge_batch(searches)
    payload: dict[str, Any] = {
        "knowledge_base": None,
        "queries": list(queries),
        "results": merged,
        "counts": {
            "queries": len(queries),
            "distinct_queries": len(answered),
            "results": len(merged),
        },
        "workspace": {"knowledge_bases": names, **_counts(merged, names)},
        "graph_generation": getattr(context.engine, "loaded_graph_generation", None),
        "elapsed_ms": (time.perf_counter() - started) * 1000.0,
    }
    expansion = retrieval.parse_expansion(criteria.expand)
    if expansion is not None:
        asked = replace(criteria, expand=expansion)
        payload["results"], payload["expansion"] = retrieval._expand(context, asked, merged)
    if request.per_query:
        payload["searches"] = [{"query": q, **searches[i]} for i, q in enumerate(queries)]
    return payload


def _counts(results: list[dict[str, Any]], names: list[str]) -> dict[str, Any]:
    counts: dict[str, int] = dict.fromkeys(names, 0)
    for hit in results:
        kb = str(hit.get("knowledge_base") or "")
        counts[kb] = counts.get(kb, 0) + 1
    return {"counts": counts}
