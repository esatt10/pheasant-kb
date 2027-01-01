from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, replace
from typing import Any

from pheasant.extensions import annotate_hits, label_passages
from pheasant.graph import okf_index
from pheasant.graph.provenance import UNRANKED_EDGE_TYPES
from pheasant.search import media_hits
from pheasant.search.criteria import (
    apply_retrieval_criteria,
    criteria_active,
    criteria_dict,
    scoped_sources,
)
from pheasant.search.vector_scope import scope_kwargs as _scope_kwargs
from pheasant.services import ServiceContext, corrections, document_uses, workspace_search
from pheasant.services.errors import InvalidRequest
from pheasant.stage_clock import stage, staged
from pheasant.telemetry import metrics

MAX_EXPANSION_DEPTH = 3
MAX_EXPANSION_NEIGHBORS = 50
MAX_EXPANSION_SEEDS = 25

DEFAULT_EXPANSION_EXCLUDES = ("has_chunk", "indexes", *sorted(UNRANKED_EDGE_TYPES))


@dataclass(frozen=True)
class GraphExpansion:
    depth: int = 1
    max_neighbors: int = 8
    edge_types: tuple[str, ...] | None = None
    exclude_edge_types: tuple[str, ...] = DEFAULT_EXPANSION_EXCLUDES

    def block(self) -> dict[str, Any]:
        return {
            "depth": self.depth,
            "max_neighbors": self.max_neighbors,
            "edge_types": list(self.edge_types) if self.edge_types else None,
            "exclude_edge_types": list(self.exclude_edge_types),
        }


_EXPANSION_KEYS = ("depth", "max_neighbors", "edge_types", "exclude_edge_types")


def parse_expansion(value: Any) -> GraphExpansion | None:
    if value is None or value is False:
        return None
    if isinstance(value, GraphExpansion):
        return value
    if value is True:
        return GraphExpansion()
    if isinstance(value, int):
        if value == 0:
            return None
        return GraphExpansion(depth=_expansion_depth(value))
    if not isinstance(value, dict):
        raise InvalidRequest(
            f"expand must be true, a depth (1-3), or an object with {', '.join(_EXPANSION_KEYS)}"
        )
    unknown = sorted(set(value) - set(_EXPANSION_KEYS))
    if unknown:
        raise InvalidRequest(
            f"expand does not take {', '.join(unknown)}; it takes {', '.join(_EXPANSION_KEYS)}"
        )
    edge_types = _edge_type_list(value.get("edge_types"), "edge_types")
    if "exclude_edge_types" in value:
        excludes = _edge_type_list(value.get("exclude_edge_types"), "exclude_edge_types") or ()
    else:
        excludes = () if edge_types else DEFAULT_EXPANSION_EXCLUDES
    max_neighbors = value.get("max_neighbors", GraphExpansion.max_neighbors)
    if (
        isinstance(max_neighbors, bool)
        or not isinstance(max_neighbors, int)
        or not 1 <= max_neighbors <= MAX_EXPANSION_NEIGHBORS
    ):
        raise InvalidRequest(
            f"expand.max_neighbors must be an integer from 1 to {MAX_EXPANSION_NEIGHBORS}"
        )
    return GraphExpansion(
        depth=_expansion_depth(value.get("depth", GraphExpansion.depth)),
        max_neighbors=max_neighbors,
        edge_types=edge_types,
        exclude_edge_types=excludes,
    )


def _expansion_depth(depth: Any) -> int:
    if (
        isinstance(depth, bool)
        or not isinstance(depth, int)
        or not 1 <= depth <= MAX_EXPANSION_DEPTH
    ):
        raise InvalidRequest(f"expand depth must be an integer from 1 to {MAX_EXPANSION_DEPTH}")
    return depth


def _edge_type_list(value: Any, name: str) -> tuple[str, ...] | None:
    if value is None:
        return None
    if isinstance(value, str) or not isinstance(value, (list, tuple)):
        raise InvalidRequest(f"expand.{name} must be a list of edge type names")
    if not all(isinstance(item, str) and item for item in value):
        raise InvalidRequest(f"expand.{name} must be a list of edge type names")
    return tuple(value)


@dataclass(frozen=True)
class SearchRequest:
    query: str
    knowledge_base: str | None = None
    mode: str = "hybrid"
    max_results: int = 10
    source_name: str | None = None
    section: str | None = None
    path_prefix: str | None = None
    exclude_documents: list[str] | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None
    memory: Any = None
    artifact_policy: Any = None
    artifacts: Any = None
    live: str | None = None
    web: Any = None
    exclude_sources: list[str] | None = None
    node_types: list[str] | None = None
    min_score: float | None = None
    source_types: list[str] | None = None
    exclude_source_types: list[str] | None = None
    source_names: list[str] | None = None
    explain: bool = False
    snapshot_id: str | None = None
    visible_after: str | None = None
    as_of: str | None = None
    trace_id: str | None = None
    expand: Any = None
    knowledge_bases: list[str] | None = None
    composition_v1: bool = False
    include_sponsors: bool | None = None
    include_trail: bool = False
    complete: bool = False
    filters: dict[str, Any] | None = None

    @property
    def filtering(self) -> bool:
        return bool(self.filters) or criteria_active(
            self.exclude_sources,
            self.node_types,
            self.min_score,
            self.source_types,
            self.exclude_source_types,
            self.source_names,
        )

    def criteria_block(self) -> dict[str, Any]:
        return criteria_dict(
            self.source_name,
            self.exclude_sources,
            self.node_types,
            self.min_score,
            self.memory,
            self.source_types,
            self.exclude_source_types,
            self.source_names,
        )


@dataclass(frozen=True)
class FilesRequest:
    task: str
    knowledge_base: str | None = None
    max_files: int = 8
    source_name: str | None = None
    section: str | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None
    memory: Any = None
    artifact_policy: Any = None


@media_hits.asked_for
def search(context: ServiceContext, request: SearchRequest) -> dict[str, Any]:
    from pheasant.services import speed

    with speed.searching(context, request) as timed:
        return timed(_search_at(context, request))


def _search_at(context: ServiceContext, request: SearchRequest) -> dict[str, Any]:
    from pheasant.services import history

    with history.reading(context, request.as_of) as instant:
        if instant is None:
            return _search_now(context, request)
        payload = _search_now(context, replace(request, as_of=_past(context, request, instant)))
        payload["as_of"] = history.describe(context, instant)
        return payload


def _past(context: ServiceContext, request: SearchRequest, instant: str) -> str:
    from pheasant.services import fluid_cut, history

    history.refuse_with(
        instant,
        mode_graph=request.mode == "graph",
        expand=parse_expansion(request.expand) is not None,
        a_composition=fluid_cut.involves_virtual(
            context, request.knowledge_base, request.knowledge_bases
        ),
    )
    return instant


def _search_now(context: ServiceContext, request: SearchRequest) -> dict[str, Any]:
    from pheasant.services import served

    hit = served.search(context, request, _search_own)
    return hit if hit is not None else _search_own(context, request)


def _search_own(context: ServiceContext, request: SearchRequest) -> dict[str, Any]:
    from pheasant.services import fluid_cut, models

    if (hit := fluid_cut.maybe_search(context, request)) is not None:
        return hit
    if workspace_search.wanted(request) is not None:
        return workspace_search.run(context, request)
    kb_id = context.knowledge_base(request.knowledge_base)
    models.follow(context)
    from pheasant.services import agentic_web, coverage, live_sources, pack_coverage

    with stage("prepare"):
        request, live = live_sources.for_search(context, kb_id, request)
        web = agentic_web.plan_search(context, request.web, request.query, kb_id, live)
        live = web.outside if web is not None else live
        request = replace(_scoped(request, context, kb_id), expand=parse_expansion(request.expand))
        snapshot = _require_snapshot(context, request.snapshot_id)
    from pheasant.search.vector_resident import reading_at_least
    from pheasant.services import visibility
    from pheasant.telemetry import usage as metering

    floor = visibility.search_floor(context, request.visible_after, kb_id)
    with metering.METER.timed(metering.SEARCH), reading_at_least(floor):
        payload = _search(context, request, kb_id, snapshot, live)
    with stage("coverage"):
        pack_coverage.attach(payload, pack_coverage.block(context.state, [kb_id]))
        coverage.attach(
            context,
            payload,
            kb_id,
            [request.source_name] if request.source_name else request.source_names or None,
            request.exclude_sources or (),
            payload.get("results") or [],
        )
        return agentic_web.finish_search(payload, web)


def _scoped(request: SearchRequest, context: ServiceContext, kb_id: str) -> SearchRequest:
    from pheasant.services import artifacts, kb_scope

    state = context.state
    scope = (request.source_name, request.source_names, request.exclude_sources)
    scope = artifacts.scope_in(context, kb_id, request.artifacts, *scope)
    configured = context.config.knowledge_base_id
    source_name, source_names, exclude_sources = kb_scope.scope(state, kb_id, configured, *scope)
    source_name, source_names = scoped_sources(source_name, source_names)
    return replace(
        request,
        source_name=source_name,
        source_names=source_names,
        exclude_sources=exclude_sources,
        artifacts=None,
    )


def _require_snapshot(context: ServiceContext, snapshot_id: str | None) -> Any:
    if not snapshot_id:
        return None
    from pheasant.persistence import time_travel
    from pheasant.services import snapshots as snapshot_service

    with time_travel.latest():
        return snapshot_service.require_current(context, snapshot_id)


def _search(
    context: ServiceContext, request: SearchRequest, kb_id: str, snapshot: Any, live: Any = None
) -> dict[str, Any]:
    scope = None
    if request.path_prefix or request.exclude_documents or request.filters:
        from pheasant.services import scope as scope_service

        scope = scope_service.resolve(
            context,
            source_name=request.source_name,
            path_prefix=request.path_prefix,
            exclude_documents=request.exclude_documents,
            principal=request.principal,
            principal_groups=request.principal_groups,
            filters=request.filters,
        )
    ranking = context.searcher.ranking_parameters()
    fetch = ranking.overfetch(request.max_results, filtering=request.filtering)
    arm_ms: dict[str, float] = {}
    started = time.perf_counter()
    try:
        payload = staged("retrieve", context.searcher.search_context)(
            kb_id,
            request.query,
            request.mode,
            fetch,
            request.source_name,
            graph=context.graph,
            principal=request.principal,
            principal_groups=request.principal_groups,
            security=context.config.security,
            section=request.section,
            memory=request.memory if request.artifact_policy is None else request.artifact_policy,
            explain=request.explain,
            **(
                {"path_prefix": scope.path_prefix, "exclude": scope.exclusion}
                if scope is not None
                else {}
            ),
            **_scope_kwargs(request.source_names, request.exclude_sources),
            **({"live": live} if live is not None else {}),
            **({"complete": True} if request.complete else {}),
            arm_ms=arm_ms,
        )
    except Exception:
        metrics.REGISTRY.inc("pheasant_search_total", mode=request.mode, outcome="error")
        raise
    finally:
        metrics.REGISTRY.observe(
            "pheasant_search_duration_seconds", time.perf_counter() - started, mode=request.mode
        )
    metrics.REGISTRY.inc("pheasant_search_total", mode=request.mode, outcome="ok")
    with stage("details"):
        return _detailed(
            context, request, kb_id, snapshot, scope, ranking, payload, started, arm_ms
        )


def _detailed(
    context: ServiceContext,
    request: SearchRequest,
    kb_id: str,
    snapshot: Any,
    scope: Any,
    ranking: Any,
    payload: dict[str, Any],
    started: float,
    arm_ms: dict[str, float],
) -> dict[str, Any]:
    if request.filtering:
        payload = dict(payload)
        payload["results"] = apply_retrieval_criteria(
            payload.get("results") or [],
            exclude_sources=request.exclude_sources,
            node_types=request.node_types,
            min_score=request.min_score,
            source_types=request.source_types,
            exclude_source_types=request.exclude_source_types,
            source_names=request.source_names,
        )[: request.max_results]
        payload["criteria"] = request.criteria_block()
    else:
        payload = dict(payload)

    if scope is not None:
        payload["scope"] = scope.as_dict()
    if request.as_of is None:
        okf_index.annotate(payload.get("results") or [], getattr(context, "graph", None))
    else:
        from pheasant.services import history

        history.annotate(context, payload.get("results") or [])
    label_passages(context.state, payload.get("results") or [])
    annotate_hits(context, payload.get("results") or [])
    corrections.attach(context, kb_id, request.query, payload)
    if request.include_trail:
        from pheasant.extensions import search_arm_hits

        trail = search_arm_hits(context, "trail", request.query, request.max_results)
        payload["results"] = [*(payload.get("results") or []), *trail]
        payload["trail"] = {"included": True, "results": len(trail)}
    payload["graph_generation"] = getattr(context.engine, "loaded_graph_generation", None)
    payload["lineage"] = _lineage(
        context,
        request,
        kb_id,
        ranking=ranking,
        snapshot=snapshot,
        payload=payload,
        elapsed_ms=(time.perf_counter() - started) * 1000.0,
        arm_ms=arm_ms,
    )
    document_uses.found(context, kb_id, request.query, payload["results"])
    if request.expand is not None:
        payload["results"], payload["expansion"] = _expand(
            context, request, payload.get("results") or []
        )
    return payload


def _expand(
    context: ServiceContext, request: SearchRequest, results: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from pheasant.graph.traversal import expand
    from pheasant.services.graph import neighbor_filter

    expansion = request.expand
    seeds: list[str] = []
    for item in results:
        seed = str(item.get("node_id") or "")
        if seed and seed not in seeds:
            seeds.append(seed)
    walked = seeds[:MAX_EXPANSION_SEEDS]
    admit = neighbor_filter(context, request.principal, request.principal_groups)
    fetch = None
    if admit is not None:
        ranking = context.searcher.ranking_parameters()
        fetch = ranking.overfetch(expansion.max_neighbors, filtering=True)
    neighbourhoods = expand(
        context.graph,
        walked,
        depth=expansion.depth,
        edge_types=list(expansion.edge_types) if expansion.edge_types else None,
        exclude_edge_types=set(expansion.exclude_edge_types) or None,
        max_neighbors=expansion.max_neighbors,
        fetch=fetch,
        admit=admit,
    )
    expanded = []
    for item in results:
        seed = str(item.get("node_id") or "")
        neighbourhood = neighbourhoods.get(seed)
        if neighbourhood is None:
            expanded.append(item)
            continue
        expanded.append({**item, "graph": {"seed": seed, **neighbourhood}})
    block = {
        **expansion.block(),
        "seeds": len(walked),
        "seeds_skipped": len(seeds) - len(walked),
        "nodes": sum(len(n["neighbors"]) for n in neighbourhoods.values()),
    }
    return expanded, block


def relevant_files(context: ServiceContext, request: FilesRequest) -> dict[str, Any]:
    kb_id = context.knowledge_base(request.knowledge_base)
    from pheasant.services import kb_scope

    if request.source_name:
        kb_scope.require_source(context, kb_id, request.source_name)
    payload = context.searcher.search_context(
        kb_id,
        request.task,
        "hybrid",
        request.max_files,
        request.source_name,
        principal=request.principal,
        principal_groups=request.principal_groups,
        security=context.config.security,
        section=request.section,
        memory=request.artifact_policy if request.artifact_policy is not None else request.memory,
    )
    seen: set[str] = set()
    files: list[dict[str, Any]] = []
    for result in kb_scope.visible_hits(context, kb_id, payload.get("results") or []):
        relative_path = result.get("relative_path")
        if relative_path and relative_path not in seen:
            seen.add(relative_path)
            files.append(result)
    return {"files": files}


MAX_BATCH_QUERIES = 25
MAX_BATCH_RESULTS = 1000


@dataclass(frozen=True)
class BatchSearchRequest:
    queries: tuple[str, ...]
    criteria: SearchRequest
    per_query: bool = True


@media_hits.asked_for
def search_batch(context: ServiceContext, request: BatchSearchRequest) -> dict[str, Any]:
    from pheasant.services import history

    criteria = request.criteria
    with history.reading(context, criteria.as_of) as instant:
        if instant is None:
            return _search_batch(context, request)
        criteria = replace(criteria, as_of=_past(context, criteria, instant))
        payload = _search_batch(context, replace(request, criteria=criteria))
        payload["as_of"] = history.describe(context, instant)
        return payload


def _search_batch(context: ServiceContext, request: BatchSearchRequest) -> dict[str, Any]:
    queries = _batch_queries(request.queries, request.criteria.max_results)
    from pheasant.services import fluid_cut, served

    if (hit := served.search_batch(context, request, queries)) is not None:
        return hit
    if (hit := fluid_cut.maybe_search_batch(context, request, queries)) is not None:
        return hit
    if workspace_search.wanted(request.criteria) is not None:
        return workspace_search.run_batch(context, request, queries)
    kb_id = context.knowledge_base(request.criteria.knowledge_base)
    expansion = parse_expansion(request.criteria.expand)
    criteria = replace(_scoped(request.criteria, context, kb_id), expand=None)
    snapshot = _require_snapshot(context, request.criteria.snapshot_id)

    started = time.perf_counter()
    answered: dict[str, dict[str, Any]] = {}
    searches: list[dict[str, Any]] = []
    from pheasant.services import live_sources
    from pheasant.telemetry import usage as metering

    for query in queries:
        if query not in answered:
            asked, live = live_sources.for_search(
                context, kb_id, replace(request.criteria, query=query)
            )
            if live is not None or asked.query != query:
                asked = replace(_scoped(asked, context, kb_id), expand=None)
            else:
                asked = replace(criteria, query=query)
            with metering.METER.timed(metering.SEARCH):
                answered[query] = _search(context, asked, kb_id, snapshot, live=live)
        searches.append(answered[query])

    merged = _merge_batch(searches)
    expansion_block = None
    if expansion is not None:
        merged, expansion_block = _expand(context, replace(criteria, expand=expansion), merged)
    hits = sum(len(payload.get("results") or []) for payload in searches)
    payload: dict[str, Any] = {
        "knowledge_base": kb_id,
        "queries": list(queries),
        "results": merged,
        "counts": {
            "queries": len(queries),
            "distinct_queries": len(answered),
            "hits": hits,
            "results": len(merged),
            "overlap": hits - len(merged),
        },
        "graph_generation": getattr(context.engine, "loaded_graph_generation", None),
        "elapsed_ms": (time.perf_counter() - started) * 1000.0,
    }
    if criteria.filtering:
        payload["criteria"] = criteria.criteria_block()
    if expansion_block is not None:
        payload["expansion"] = expansion_block
    from pheasant.services import coverage, pack_coverage

    pack_coverage.attach(payload, pack_coverage.block(context.state, [kb_id]))
    coverage.attach(context, payload, kb_id, hits=merged)
    live_runs = [p["live"] for p in answered.values() if p.get("live")]
    if live_runs:
        payload["live"] = live_runs
    if skipped := sorted({arm for p in answered.values() for arm in p.get("arms_skipped") or []}):
        payload["arms_skipped"] = skipped
    if request.per_query:
        payload["searches"] = [{"query": query, **searches[i]} for i, query in enumerate(queries)]
    return payload


def _batch_queries(queries: Any, max_results: int) -> tuple[str, ...]:
    if isinstance(queries, str) or not isinstance(queries, (list, tuple)) or not queries:
        raise InvalidRequest("queries must be a non-empty list of query strings")
    if len(queries) > MAX_BATCH_QUERIES:
        raise InvalidRequest(
            f"A batch holds at most {MAX_BATCH_QUERIES} queries; this one has {len(queries)}. "
            "Split it into several calls."
        )
    for index, query in enumerate(queries):
        if not isinstance(query, str) or not query.strip():
            raise InvalidRequest(f"queries[{index}] is empty; every query needs text")
    requested = len(queries) * max(1, int(max_results or 1))
    if requested > MAX_BATCH_RESULTS:
        raise InvalidRequest(
            f"A batch may ask for at most {MAX_BATCH_RESULTS} hits in total; "
            f"{len(queries)} queries × max_results {max_results} is {requested}. "
            "Lower max_results or split the batch."
        )
    return tuple(queries)


def _merge_batch(searches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for query_index, payload in enumerate(searches):
        for rank, item in enumerate(payload.get("results") or []):
            key = str(item.get("chunk_id") or item.get("node_id") or f"#{query_index}:{rank}")
            entry = merged.get(key)
            if entry is None:
                merged[key] = {
                    "item": item,
                    "rank": rank,
                    "first": (query_index, rank),
                    "queries": [query_index],
                }
                continue
            if query_index not in entry["queries"]:
                entry["queries"].append(query_index)
            if rank < entry["rank"]:
                entry["item"], entry["rank"] = item, rank
    ordered = sorted(
        merged.values(), key=lambda entry: (entry["rank"], -len(entry["queries"]), entry["first"])
    )
    return [
        {
            **entry["item"],
            "batch": {"best_rank": entry["rank"] + 1, "matched_queries": entry["queries"]},
        }
        for entry in ordered
    ]


def _query_id(kb_id: str, request: SearchRequest, snapshot_id: str | None) -> str:
    digest = hashlib.blake2b(digest_size=16)
    for part in (
        kb_id,
        request.query,
        request.mode,
        str(request.max_results),
        snapshot_id or "",
        request.as_of or "",
        request.principal or "",
        json.dumps(request.criteria_block(), sort_keys=True, default=str),
    ):
        digest.update(str(part).encode("utf-8"))
        digest.update(b"\x1f")
    return "q-" + digest.hexdigest()


def _lineage(
    context: ServiceContext,
    request: SearchRequest,
    kb_id: str,
    *,
    ranking: Any,
    snapshot: dict[str, Any] | None,
    payload: dict[str, Any],
    elapsed_ms: float,
    arm_ms: dict[str, float],
) -> dict[str, Any]:
    results = payload.get("results") or []
    memory_policy = payload.get("memory_policy")
    return {
        "query_id": _query_id(kb_id, request, request.snapshot_id),
        "knowledge_base": kb_id,
        "state": {
            "snapshot_id": request.snapshot_id,
            "snapshot_current": None if snapshot is None else bool(snapshot["current"]),
            "graph_generation": payload.get("graph_generation"),
            "ranking": ranking.describe(),
            "memory": {
                "enabled": memory_enabled(context),
                "policy": memory_policy,
                "steering": payload.get("memory_steering"),
            },
            "as_of": request.as_of,
            "principal": request.principal,
            "principal_groups": list(request.principal_groups or []),
            "acl_enforced": bool(
                getattr(getattr(context.config, "security", None), "acl_enforced", False)
            ),
            "criteria": payload.get("criteria") or request.criteria_block(),
            "mode": request.mode,
            "max_results": request.max_results,
        },
        "timing": {
            "retrieval_ms": round(elapsed_ms, 3),
            "arms_ms": {name: arm_ms[name] for name in sorted(arm_ms)},
            "truncated": len(results) >= request.max_results,
            "returned": len(results),
        },
        "trace_id": request.trace_id,
    }


def memory_enabled(context: ServiceContext) -> bool:
    try:
        from pheasant.artifacts.store import memory_source

        return memory_source(context.config, context.state) is not None
    except Exception:  # noqa: BLE001 - lineage must never break a search
        return False
