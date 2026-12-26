from __future__ import annotations

import logging
import posixpath
from collections import Counter
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

from pheasant.graph import okf_index
from pheasant.graph.enrichment import EnrichmentEdge, EnrichmentNode, _node_id, _slug_part
from pheasant.graph.okf_detect import (  # noqa: F401 - re-exported for callers
    BOILERPLATE_FILENAMES,
    MIN_CONCEPT_SHARE,
    MIN_CONCEPTS,
    Bundle,
    SourceArtifact,
    _ancestors,
    _depth_key,
    _is_external,
    _norm,
    _within,
    detect_bundles,
)
from pheasant.ingestion.okf import INDEX_FILENAME, LOG_FILENAME, at_least, current_trust_tier
from pheasant.ingestion.pipeline import utc_now

logger = logging.getLogger(__name__)

ENRICHMENT_PASS = "okf"

BUNDLE_NODE_TYPE = "okf_bundle"
CONCEPT_TYPE_NODE_TYPE = "okf_type"
TAG_NODE_TYPE = "tag"

COMPUTATION_EDGE_TYPES = {
    "executor": "executed_by",
    "attester": "attested_by",
    "computation": "computed_by",
}
OKF_EDGE_TYPES = frozenset(
    {
        "contains",
        "links_to",
        "derived_from",
        "tagged_with",
        "supersedes",
        *COMPUTATION_EDGE_TYPES.values(),
    }
)


@dataclass
class OkfPlan:
    nodes: list[EnrichmentNode] = field(default_factory=list)
    edges: list[EnrichmentEdge] = field(default_factory=list)
    bundles: list[dict[str, Any]] = field(default_factory=list)


def plan_source(
    kb_id: str,
    source_name: str,
    artifacts: list[SourceArtifact],
) -> OkfPlan:
    plan = OkfPlan()
    bundles = detect_bundles(artifacts)
    if not bundles:
        return plan
    by_path = {_norm(a.relative_path): a for a in artifacts}
    by_lower: dict[str, SourceArtifact] = {}
    for path, artifact in sorted(by_path.items()):
        by_lower.setdefault(path.lower(), artifact)
    source_node = f"source:{kb_id}:{source_name}"
    for bundle in bundles:
        members = sorted(
            (a for path, a in by_path.items() if _within(posixpath.dirname(path), bundle.root)),
            key=lambda a: _norm(a.relative_path),
        )
        planner = _BundlePlanner(kb_id, source_name, source_node, bundle, by_path, by_lower)
        planner.plan(members)
        plan.nodes.extend(planner.nodes)
        plan.edges.extend(planner.edges)
        plan.bundles.append(planner.report)
    return plan


def artifact_attrs(graph: Any, artifact: Any) -> dict[str, Any]:
    okf = getattr(artifact, "okf", None)
    if okf:
        return {"okf": okf}
    previous = graph.nodes.get(artifact.id) or {}
    return {"okf": None} if previous.get("okf") else {}


def apply_source(builder: Any, source_name: str) -> dict[str, Any]:
    source_node = f"source:{builder.kb_id}:{source_name}"
    if source_node not in builder.graph:
        return _NOTHING.copy()
    state = _row_state(builder.graph)
    owned_scope = OWNED_SCOPE.format(kb=builder.kb_id, source=source_name)
    if state is not None and state.get_fingerprint(owned_scope) == OWNS_NOTHING:
        carries = getattr(builder.graph, "source_carries", None)
        if carries is not None and not carries(source_name, "okf"):
            return _NOTHING.copy()
        plan = _plan(builder, source_name, _source_artifacts(builder.graph, source_node))
        if not (plan.nodes or plan.edges):
            return _NOTHING.copy()
    artifacts, owned_edges, owned_nodes = _source_inputs(builder.graph, source_node)
    plan = _plan(builder, source_name, artifacts)
    for node in plan.nodes:
        builder.upsert_node(node.id, node.type, node.label, dict(node.attrs))
    for edge in plan.edges:
        builder.upsert_edge(edge.source, edge.target, edge.type, dict(edge.attrs))

    wanted_edges = {(edge.source, edge.target, edge.type) for edge in plan.edges}
    stale_by_pair: dict[tuple[str, str], set[str]] = {}
    for source, target, edge_type in owned_edges - wanted_edges:
        stale_by_pair.setdefault((source, target), set()).add(edge_type)
    removed_edges = 0
    for (source, target), types in sorted(stale_by_pair.items()):
        removed_edges += builder.graph.remove_edges_where(
            source,
            target,
            lambda attrs, types=types: (
                attrs.get("type") in types and attrs.get("enrichment_pass") == ENRICHMENT_PASS
            ),
        )
    stale_nodes = owned_nodes - {node.id for node in plan.nodes}
    if stale_nodes:
        builder.graph.remove_nodes_from(stale_nodes)
    for bundle in plan.bundles:
        logger.info(
            "OKF bundle %s in %s (%s): %s concepts, types %s, trust %s",
            bundle["okf_root"] or ".",
            source_name,
            bundle["detection"],
            bundle["concept_count"],
            bundle["type_counts"],
            bundle["trust_counts"],
        )
    if state is not None:
        owns = OWNS_SOMETHING if (plan.nodes or plan.edges) else OWNS_NOTHING
        state.set_fingerprint(owned_scope, owns, utc_now())
    return {
        "bundles": plan.bundles,
        "edges": len(plan.edges),
        "removed_edges": removed_edges,
        "removed_nodes": len(stale_nodes),
    }


OWNED_SCOPE = "okf-owned:{kb}:{source}"
OWNS_NOTHING = "none"
OWNS_SOMETHING = "some"
_NOTHING = {"bundles": [], "edges": 0, "removed_edges": 0, "removed_nodes": 0}


def _row_state(graph: Any) -> Any:
    if not getattr(graph, "is_row_working_set", False):
        return None
    return getattr(getattr(graph, "rows", None), "state", None)


def _plan(builder: Any, source_name: str, artifacts: list[SourceArtifact]) -> OkfPlan:
    if not builder.config.graph.okf_bundles:
        return OkfPlan()
    return plan_source(builder.kb_id, source_name, artifacts)


def _artifact_ids(graph: Any, source_node: str) -> list[str]:
    return [
        target
        for _, target, edge_map in graph.out_edges(source_node)
        if any(data.get("type") == "indexes" for data in edge_map.values())
    ]


def _source_artifacts(graph: Any, source_node: str) -> list[SourceArtifact]:
    with graph.reading():
        artifact_ids = _artifact_ids(graph, source_node)
        prefetch = getattr(graph, "prefetch_nodes", None)
        if prefetch is not None:
            prefetch(artifact_ids)
        artifacts = []
        for artifact_id in artifact_ids:
            attrs = graph.nodes.get(artifact_id) or {}
            if relative_path := attrs.get("relative_path"):
                artifacts.append(
                    SourceArtifact(artifact_id, str(relative_path), attrs.get("okf") or None)
                )
    return artifacts


def _source_inputs(
    graph: Any, source_node: str
) -> tuple[list[SourceArtifact], set[tuple[str, str, str]], set[str]]:
    artifacts: list[SourceArtifact] = []
    owned_edges: set[tuple[str, str, str]] = set()
    owned_nodes: set[str] = set()

    def collect(node_id: str) -> list[str]:
        targets = []
        for source, target, edge_map in graph.out_edges(node_id):
            for data in edge_map.values():
                if data.get("enrichment_pass") == ENRICHMENT_PASS:
                    owned_edges.add((source, target, str(data.get("type"))))
                    targets.append(target)
        return targets

    with graph.reading():
        artifact_ids = _artifact_ids(graph, source_node)
        prefetch = getattr(graph, "prefetch_nodes", None)
        if prefetch is not None:
            prefetch(artifact_ids)
        frontier = collect(source_node)
        while frontier:
            node_id = frontier.pop()
            attrs = graph.nodes.get(node_id) or {}
            if attrs.get("enrichment_pass") != ENRICHMENT_PASS or node_id in owned_nodes:
                continue
            owned_nodes.add(node_id)
            frontier.extend(collect(node_id))
        for artifact_id in artifact_ids:
            attrs = graph.nodes.get(artifact_id) or {}
            relative_path = attrs.get("relative_path")
            if not relative_path:
                continue
            artifacts.append(
                SourceArtifact(artifact_id, str(relative_path), attrs.get("okf") or None)
            )
            for target in collect(artifact_id):
                target_attrs = graph.nodes.get(target) or {}
                if target_attrs.get("enrichment_pass") == ENRICHMENT_PASS:
                    owned_nodes.add(target)
    return artifacts, owned_edges, owned_nodes


class _BundlePlanner:
    def __init__(
        self,
        kb_id: str,
        source_name: str,
        source_node: str,
        bundle: Bundle,
        by_path: dict[str, SourceArtifact],
        by_lower: dict[str, SourceArtifact],
    ):
        self.kb_id = kb_id
        self.source_name = source_name
        self.source_node = source_node
        self.bundle = bundle
        self.by_path = by_path
        self.by_lower = by_lower
        self.bundle_id = f"okf_bundle:{source_name}:{bundle.root or '.'}"
        self.nodes: list[EnrichmentNode] = []
        self.edges: list[EnrichmentEdge] = []
        self._edge_index: dict[tuple[str, str, str], int] = {}
        self._node_ids: set[str] = set()
        self.broken_links = 0
        self.strict = at_least(bundle.okf_version, 0, 3)
        self.report: dict[str, Any] = {}

    def plan(self, members: list[SourceArtifact]) -> None:
        concepts = [a for a in members if (a.okf or {}).get("role") == "concept"]
        reserved = [
            a
            for a in members
            if posixpath.basename(_norm(a.relative_path)).lower() in {INDEX_FILENAME, LOG_FILENAME}
            and (a.okf or {}).get("role") in {"index", "log"}
        ]
        type_counts = Counter(str(a.okf["type"]) for a in concepts)
        type_labels: dict[str, str] = {}
        for label in sorted(type_counts):
            type_labels.setdefault(_slug_part(label), label)
        tag_counts = Counter(tag for a in concepts for tag in a.okf.get("tags") or [])

        for slug, label in sorted(type_labels.items()):
            count = sum(n for name, n in type_counts.items() if _slug_part(name) == slug)
            self._node(
                self._type_id(slug),
                CONCEPT_TYPE_NODE_TYPE,
                label,
                {"okf_type": label, "okf_root": self.bundle.root, "concept_count": count},
            )
            self._edge(self.bundle_id, self._type_id(slug), "contains", {})
        for tag in sorted(tag_counts):
            self._node(
                self._tag_id(tag),
                TAG_NODE_TYPE,
                tag,
                {"tag": tag, "okf_root": self.bundle.root, "concept_count": tag_counts[tag]},
            )

        for artifact in reserved:
            self._edge(
                self.bundle_id,
                artifact.node_id,
                "contains",
                {"okf_role": artifact.okf["role"]},
            )
            if artifact.okf["role"] == "index":
                self._index_edges(artifact)
            else:
                self._log_edges(artifact)

        for artifact in concepts:
            self._concept_edges(artifact)
        self._supersedes(concepts)
        self._nearest_index_edges(members, reserved)

        trust = Counter(str(self._trust(a.okf) or "unverified") for a in concepts)
        status = Counter(str(a.okf.get("status") or "stable") for a in concepts)
        computations = sum(1 for a in concepts if a.okf.get("computation"))
        label = posixpath.basename(self.bundle.root) or self.source_name
        bundle_attrs = {
            "okf_root": self.bundle.root,
            "detection": self.bundle.detection,
            "okf_version": self.bundle.okf_version,
            "concept_count": len(concepts),
            "type_counts": dict(sorted(type_counts.items())),
            "trust_counts": dict(sorted(trust.items())),
            "status_counts": dict(sorted(status.items())),
            "attested_computations": computations,
            "tag_count": len(tag_counts),
            "broken_links": self.broken_links,
            **self._about(reserved),
        }
        self.nodes.insert(
            0,
            EnrichmentNode(
                self.bundle_id,
                BUNDLE_NODE_TYPE,
                label,
                {"source_id": self.source_name, "enrichment_pass": ENRICHMENT_PASS, **bundle_attrs},
            ),
        )
        self._edge(self.source_node, self.bundle_id, "contains", {})
        self.report = {"bundle_id": self.bundle_id, "label": label, **bundle_attrs}

    def _concept_edges(self, artifact: SourceArtifact) -> None:
        okf = artifact.okf or {}
        path = _norm(artifact.relative_path)
        concept_id = _concept_id(path, self.bundle.root)
        self._edge(
            self._type_id(_slug_part(str(okf["type"]))),
            artifact.node_id,
            "contains",
            {
                "concept_id": concept_id,
                "status": okf.get("status"),
                "trust_tier": self._trust(okf),
            },
        )
        for tag in okf.get("tags") or []:
            self._edge(artifact.node_id, self._tag_id(tag), "tagged_with", {"tag": tag})

        for link in okf.get("links") or []:
            target = self._resolve(link["target"], path)
            if target is None:
                if not _is_external(link["target"]):
                    self.broken_links += 1
                continue
            self._edge(
                artifact.node_id,
                target.node_id,
                "links_to",
                {"relation": "body_link", "text": link.get("text") or None},
            )

        citations = okf.get("citations") or {}
        for source in okf.get("sources") or []:
            resource = str(source["resource"])
            target_id = self._source_target(resource, path)
            attrs = {
                "relation": "okf_source",
                "source_key": source.get("id"),
                "title": source.get("title"),
                "author": source.get("author"),
                "usage_count": source.get("usage_count"),
                "last_modified": source.get("last_modified"),
                "usage_window": source.get("usage_window"),
                "citations": citations.get(source.get("id"), 0) if source.get("id") else 0,
            }
            self._edge(artifact.node_id, target_id, "derived_from", attrs)

        computation = okf.get("computation") or {}
        for key, edge_type in COMPUTATION_EDGE_TYPES.items():
            value = computation.get(key)
            resource = value.get("resource") if isinstance(value, dict) else value
            if not resource:
                continue
            target_id = self._source_target(str(resource), path, reference_type=f"okf_{key}")
            attrs: dict[str, Any] = {"runtime": computation.get("runtime")}
            if key == "executor" and isinstance(value, dict):
                attrs["receipt"] = value.get("receipt") or []
            self._edge(artifact.node_id, target_id, edge_type, attrs)

    def _about(self, reserved: list[SourceArtifact]) -> dict[str, Any]:
        for artifact in reserved:
            if posixpath.dirname(_norm(artifact.relative_path)) == self.bundle.root:
                if about := (artifact.okf or {}).get("about"):
                    return {f"bundle_{k}": v for k, v in about.items()}
        return {}

    def _trust(self, okf: dict[str, Any]) -> Any:
        return current_trust_tier(okf) if self.strict else okf.get("trust_tier")

    def _index_edges(self, artifact: SourceArtifact) -> None:
        path = _norm(artifact.relative_path)
        for entry in (artifact.okf or {}).get("entries") or []:
            target = self._resolve(entry["target"], path)
            if target is None:
                if not _is_external(entry["target"]):
                    self.broken_links += 1
                continue
            self._edge(
                artifact.node_id,
                target.node_id,
                "links_to",
                {
                    "relation": "index_entry",
                    "title": entry.get("title") or None,
                    "description": entry.get("description"),
                    "section": entry.get("section"),
                },
            )

    def _log_edges(self, artifact: SourceArtifact) -> None:
        path = _norm(artifact.relative_path)
        history: dict[str, list[dict[str, Any]]] = {}
        resolved: dict[str, SourceArtifact] = {}
        for entry in (artifact.okf or {}).get("entries") or []:
            for raw in entry.get("targets") or []:
                target = self._resolve(raw, path)
                if target is None:
                    continue
                resolved[target.node_id] = target
                history.setdefault(target.node_id, []).append(
                    {"date": entry.get("date"), "action": entry.get("action")}
                )
        for node_id in sorted(history):
            entries = history[node_id]
            self._edge(
                artifact.node_id,
                node_id,
                "links_to",
                {
                    "relation": "log_entry",
                    "entries": entries,
                    "last_date": max(str(e.get("date") or "") for e in entries) or None,
                },
            )

    def _nearest_index_edges(
        self, members: list[SourceArtifact], reserved: list[SourceArtifact]
    ) -> None:
        for source, target, attrs in okf_index.plan_edges(
            members, reserved, self._resolve, self.bundle.root
        ):
            self._edge(source, target, okf_index.EDGE_TYPE, attrs)

    def _supersedes(self, concepts: list[SourceArtifact]) -> None:
        by_node = {a.node_id: a for a in concepts}
        for artifact in concepts:
            okf = artifact.okf or {}
            if okf.get("status") != "deprecated":
                continue
            named = okf.get("superseded_by")
            moved = self._resolve(str(named), _norm(artifact.relative_path)) if named else None
            if moved is not None and moved.node_id in by_node:
                self._edge(moved.node_id, artifact.node_id, "supersedes", {"rule": "superseded_by"})
                continue
            successors: set[str] = set()
            for link in okf.get("links") or []:
                target = self._resolve(link["target"], _norm(artifact.relative_path))
                candidate = by_node.get(target.node_id) if target else None
                if (
                    candidate is not None
                    and candidate.node_id != artifact.node_id
                    and (candidate.okf or {}).get("status") != "deprecated"
                    and (candidate.okf or {}).get("type") == okf.get("type")
                ):
                    successors.add(candidate.node_id)
            if len(successors) == 1:
                self._edge(
                    successors.pop(),
                    artifact.node_id,
                    "supersedes",
                    {"rule": "deprecated_links_to_current_of_same_type"},
                )

    def _resolve(self, target: str, document: str) -> SourceArtifact | None:
        if _is_external(target):
            return None
        cleaned = unquote(target.split("#", 1)[0].split("?", 1)[0].strip())
        if not cleaned:
            return None
        root = self.bundle.root
        if cleaned.startswith("/"):
            candidates = [posixpath.join(root, cleaned.lstrip("/"))]
        else:
            candidates = [posixpath.join(posixpath.dirname(document), cleaned)]
            if not self.strict:
                candidates.append(posixpath.join(root, cleaned))
        for candidate in candidates:
            normalized = _norm(posixpath.normpath(candidate)) if candidate else ""
            if normalized in {"", "."}:
                normalized = ""
            if normalized.startswith("..") or not _within(
                posixpath.dirname(normalized) if normalized else "", root
            ):
                continue
            for option in (
                normalized,
                posixpath.join(normalized, INDEX_FILENAME) if normalized else INDEX_FILENAME,
                f"{normalized}.md",
            ):
                found = self.by_path.get(option) or self.by_lower.get(option.lower())
                if found is not None and _within(
                    posixpath.dirname(_norm(found.relative_path)), root
                ):
                    return found
        return None

    def _source_target(
        self, resource: str, document: str, reference_type: str = "okf_source"
    ) -> str:
        target = None if _is_external(resource) else self._resolve(resource, document)
        if target is not None:
            return target.node_id
        stub_id = _node_id(
            "external_reference", self.kb_id, self.source_name, reference_type, resource
        )
        kind = (
            "url"
            if _is_external(resource)
            else "scope"
            if any(ch.isspace() for ch in resource)
            else "unresolved_path"
        )
        self._node(
            stub_id,
            "external_reference",
            resource,
            {
                "reference": resource,
                "reference_type": reference_type,
                "resource_kind": kind,
                "okf_root": self.bundle.root,
            },
        )
        return stub_id

    def _type_id(self, slug: str) -> str:
        return f"okf_type:{self.source_name}:{self.bundle.root or '.'}:{slug}"

    def _tag_id(self, tag: str) -> str:
        return f"tag:{self.source_name}:{self.bundle.root or '.'}:{_slug_part(tag)}"

    def _node(self, node_id: str, node_type: str, label: str, attrs: dict[str, Any]) -> None:
        if node_id in self._node_ids:
            return
        self._node_ids.add(node_id)
        self.nodes.append(
            EnrichmentNode(
                node_id,
                node_type,
                label,
                {"source_id": self.source_name, "enrichment_pass": ENRICHMENT_PASS, **attrs},
            )
        )

    def _edge(self, source: str, target: str, edge_type: str, attrs: dict[str, Any]) -> None:
        if source == target:
            return
        key = (source, target, edge_type)
        payload = {"source_id": self.source_name, "enrichment_pass": ENRICHMENT_PASS, **attrs}
        if key in self._edge_index:
            existing = self.edges[self._edge_index[key]]
            self.edges[self._edge_index[key]] = EnrichmentEdge(
                source, target, edge_type, {**payload, **existing.attrs}
            )
            return
        self._edge_index[key] = len(self.edges)
        self.edges.append(EnrichmentEdge(source, target, edge_type, payload))


def _concept_id(path: str, root: str) -> str:
    relative = path[len(root) + 1 :] if root else path
    return relative[:-3] if relative.lower().endswith(".md") else relative
