from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from typing import Any

from pheasant.graph.provenance import PROVENANCE_ATTRIBUTES, UNRANKED_EDGE_TYPES
from pheasant.graph.simple import UNSEARCHED_NODE_TYPES, SimpleMultiDiGraph
from pheasant.request_budget import remaining_seconds, tightened
from pheasant.search.criteria import arm_scope, source_admits
from pheasant.search.text_store import _STOPWORDS
from pheasant.stage_clock import cut_off

logger = logging.getLogger(__name__)

_SKIP_KEYS = {
    "created_at",
    "updated_at",
    "knowledge_base_id",
    "hash",
    "text_hash",
    "sha256",
    "id",
    "key",
    *PROVENANCE_ATTRIBUTES,
}

_STRUCTURED_KEYS = {"label", "name", "qualified_name", "type"}


def search_graph(
    graph: SimpleMultiDiGraph,
    query: str,
    max_results: int = 10,
    source_name: str | None = None,
    include_relationships: bool = True,
    node_index: Any = None,
    wasm_relationship_search: bool = False,
    source_names: list[str] | None = None,
    partial: bool = False,
) -> list[dict[str, Any]]:
    scoped = None if source_name else source_names
    remote = getattr(graph, "remote_search", None)
    if callable(remote):
        extra: dict[str, Any] = {"source_names": list(scoped)} if scoped is not None else {}
        if partial:
            extra["partial"] = True
        return remote(
            query=query,
            max_results=max_results,
            source_name=source_name,
            include_relationships=include_relationships,
            wasm_relationship_search=wasm_relationship_search,
            **extra,
        )
    scope = arm_scope(source_name, scoped)

    q = query.strip().lower()
    tokens = _tokens(query)
    if not q and not tokens:
        return []

    node_hits: list[tuple[float, str, str, dict[str, Any], str | None]] = []
    candidates = None
    resolved: dict[str, dict[str, Any]] | None = None
    joined = getattr(graph, "search_candidates", None)
    if node_index is not None:
        if callable(joined):
            resolved = joined(node_index, tokens, scope)
        else:
            candidates = node_index.candidates(tokens, source_name=scope)

    matcher = _reject_matcher(tokens, q)
    with graph.reading():
        blobs = graph.search_blobs()
        if resolved is not None:
            walk: Any = resolved.items()
        elif candidates is not None:
            walk = _candidate_nodes(graph, candidates)
        else:
            walk = graph.iter_nodes()
        for node_id, attrs in walk:
            if not attrs or attrs.get("type") in UNSEARCHED_NODE_TYPES:
                continue
            if not source_admits(scope, attrs.get("source_id")):
                continue
            blob = blobs.get(node_id)
            if blob is not None and not _may_match(blob, tokens, q, matcher):
                continue
            score, field = _node_score(attrs, tokens, q)
            if score <= 0:
                continue
            node_hits.append((score, str(attrs.get("label") or node_id), node_id, attrs, field))

    node_hits.sort(key=lambda item: (-item[0], item[1]))
    results = [
        _node_result(node_id, attrs, score, field)
        for score, _title, node_id, attrs, field in node_hits[:max_results]
    ]

    if include_relationships and len(results) < max_results:
        rel_hits = _in_time(
            lambda: _relationship_hits(graph, tokens, q, scope, wasm_relationship_search), partial
        )
        rel_hits.sort(key=lambda item: -item[0])
        for _, hit in rel_hits[: max_results - len(results)]:
            results.append(hit)

    for rank, item in enumerate(results, start=1):
        item["rank"] = rank
    return results


CANDIDATE_BLOCK = 500
RETURN_SECONDS = 0.02


def _in_time(run: Callable[[], list[Any]], partial: bool) -> list[Any]:
    left = remaining_seconds() if partial else None
    if left is None:
        return run()
    if left <= RETURN_SECONDS:
        cut_off()
        return []
    with tightened(left - RETURN_SECONDS):
        try:
            return run()
        except Exception:
            if (remaining_seconds() or 0.0) > RETURN_SECONDS:
                raise
            cut_off()
            return []


def _candidate_nodes(graph: SimpleMultiDiGraph, candidates: Iterable[str]):
    batch = getattr(graph, "prefetch_nodes", None)
    ids = list(candidates)
    if not callable(batch):
        for node_id in ids:
            yield node_id, (graph.nodes.get(node_id) or {})
        return
    for start in range(0, len(ids), CANDIDATE_BLOCK):
        block = ids[start : start + CANDIDATE_BLOCK]
        found = batch(block, materialized=True)
        for node_id in block:
            attrs = found.get(node_id)
            if attrs is not None:
                yield node_id, attrs


def _reject_matcher(tokens: list[str], q: str) -> re.Pattern[str] | None:
    terms = [re.escape(term) for term in {*tokens, q} if term]
    if not terms:
        return None
    return re.compile("|".join(terms))


def _may_match(
    blob: str,
    tokens: list[str],
    q: str,
    matcher: re.Pattern[str] | None = None,
) -> bool:
    if matcher is not None:
        return matcher.search(blob) is not None
    if q and q in blob:
        return True
    return any(token in blob for token in tokens)


def _relationship_hits(
    graph: SimpleMultiDiGraph,
    tokens: list[str],
    q: str,
    source_name: Any,
    wasm_relationship_search: bool = False,
) -> list[tuple[float, dict[str, Any]]]:
    hits: list[tuple[float, dict[str, Any]]] = []
    with graph.reading():
        if wasm_relationship_search:
            hits.extend(_scan_edges_accelerated(graph, tokens, q, source_name))
        else:
            hits.extend(_scan_edges(graph, tokens, q, source_name))
    return hits


def _scan_edges_accelerated(
    graph: SimpleMultiDiGraph,
    tokens: list[str],
    q: str,
    source_name: Any,
) -> list[tuple[float, dict[str, Any]]]:
    try:
        from pheasant.sandbox.accel import scan_edges_wasm

        return scan_edges_wasm(graph, tokens, q, source_name)
    except Exception:
        logger.warning(
            "WASM relationship search failed; falling back to pure Python", exc_info=True
        )
        return _scan_edges(graph, tokens, q, source_name)


def _edge_candidates(graph: SimpleMultiDiGraph, tokens: list[str], source_name: Any):
    narrow = getattr(graph, "candidate_edges", None)
    if callable(narrow) and tokens:
        return narrow(tokens, source_name)
    return graph.iter_edges()


def _primed_candidates(graph: SimpleMultiDiGraph, nodes: Any, tokens: list[str], source_name):
    edges = _edge_candidates(graph, tokens, source_name)
    prime = getattr(nodes, "prime", None)
    if not callable(prime):
        return edges
    edges = list(edges)
    prime(endpoint for pair, _edges in edges for endpoint in pair)
    return edges


def _scan_edges(
    graph: SimpleMultiDiGraph,
    tokens: list[str],
    q: str,
    source_name: Any,
) -> list[tuple[float, dict[str, Any]]]:
    hits: list[tuple[float, dict[str, Any]]] = []
    nodes = graph.node_map()
    candidates = _primed_candidates(graph, nodes, tokens, source_name)
    for (source, target), edge_map in candidates:
        source_label = str((nodes.get(source) or {}).get("label") or source)
        target_label = str((nodes.get(target) or {}).get("label") or target)
        for _key, data in edge_map.items():
            if not source_admits(source_name, data.get("source_id")):
                continue
            etype = str(data.get("type") or "related")
            if etype in UNRANKED_EDGE_TYPES:
                continue
            type_score = _field_score(etype, tokens, q, 0.65, 0.55, 0.45)
            endpoint_score = max(
                _field_score(source_label, tokens, q, 0.5, 0.4, 0.3),
                _field_score(target_label, tokens, q, 0.5, 0.4, 0.3),
            )
            attr_score = 0.0
            for attr_key, value in data.items():
                if attr_key in _SKIP_KEYS or attr_key == "type":
                    continue
                attr_score = max(
                    attr_score, _field_score(_stringify(value), tokens, q, 0.5, 0.35, 0.3)
                )
            score = max(type_score, endpoint_score, attr_score)
            if score <= 0:
                continue
            hits.append(
                (
                    score,
                    {
                        "kind": "relationship",
                        "node_id": source,
                        "type": "relationship",
                        "edge_type": etype,
                        "source": source,
                        "target": target,
                        "source_label": source_label,
                        "target_label": target_label,
                        "source_id": data.get("source_id"),
                        "title": f"{source_label} —{etype}→ {target_label}",
                        "label": etype,
                        "score": round(score, 3),
                        "reason": "Graph relationship match",
                        "summary": f"{source_label} {etype} {target_label}",
                    },
                )
            )
    return hits


def _node_result(
    node_id: str, attrs: dict[str, Any], score: float, field: str | None
) -> dict[str, Any]:
    label = str(attrs.get("label") or node_id)
    result = {
        "kind": "node",
        "node_id": node_id,
        "type": attrs.get("type"),
        "title": label,
        "label": label,
        "relative_path": attrs.get("relative_path"),
        "source_id": attrs.get("source_id"),
        "score": round(score, 3),
        "match": field,
        "reason": f"Graph node match on {field}" if field else "Graph node match",
        "summary": _node_summary(attrs),
        "provenance": attrs.get("provenance")
        or {
            "source_id": attrs.get("source_id"),
            "relative_path": attrs.get("relative_path"),
            "path": attrs.get("path"),
        },
    }
    if attrs.get("artifact_id"):
        result["artifact_id"] = attrs["artifact_id"]
    return result


def _node_summary(attrs: dict[str, Any]) -> str:
    summary = attrs.get("summary")
    if summary:
        return str(summary)[:240]
    relative = attrs.get("relative_path")
    if relative:
        return str(relative)
    return str(attrs.get("label") or "")[:240]


def _node_score(attrs: dict[str, Any], tokens: list[str], q: str) -> tuple[float, str | None]:
    candidates: list[tuple[float, str]] = []
    label = str(attrs.get("label") or "")
    if label:
        candidates.append((_field_score(label, tokens, q, 1.0, 0.9, 0.6), "label"))
    name = str(attrs.get("name") or attrs.get("qualified_name") or "")
    if name:
        candidates.append((_field_score(name, tokens, q, 0.95, 0.85, 0.55), "name"))
    ntype = str(attrs.get("type") or "")
    if ntype and any(token in ntype.lower() for token in tokens):
        candidates.append((0.5, "type"))
    for key, value in attrs.items():
        if key in _SKIP_KEYS or key in _STRUCTURED_KEYS:
            continue
        text = _stringify(value)
        if not text:
            continue
        score = _field_score(text, tokens, q, 0.7, 0.45, 0.3)
        if score > 0:
            candidates.append((score, f"attribute:{key}"))
    if not candidates:
        return 0.0, None
    return max(candidates, key=lambda item: item[0])


def _field_score(
    text: str,
    tokens: list[str],
    q: str,
    base_exact: float,
    base_all: float,
    base_any: float,
) -> float:
    if not text:
        return 0.0
    low = text.lower()
    if q:
        if low == q:
            return base_exact
        if q in low:
            return (base_exact + base_all) / 2
    if not tokens:
        return 0.0
    hits = 0
    for token in tokens:
        if token in low:
            hits += 1
    if hits == len(tokens):
        return base_all
    return base_any if hits else 0.0


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple, set)):
        return " ".join(_stringify(item) for item in value)
    if isinstance(value, dict):
        return " ".join(_stringify(item) for item in value.values())
    return str(value)


def _tokens(query: str) -> list[str]:
    tokens: set[str] = set()
    for raw in re.findall(r"[A-Za-z0-9_]{2,}", query.lower()):
        tokens.add(raw)
        for part in re.split(r"[_\W]+", raw):
            if len(part) > 1:
                tokens.add(part)
    content = {token for token in tokens if token not in _STOPWORDS}
    return sorted(content or tokens)
