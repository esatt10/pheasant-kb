from __future__ import annotations

import logging
from collections.abc import Generator
from typing import Any

from pheasant.config.schema import PheasantConfig, SourceConfig
from pheasant.extensions import extension_sources
from pheasant.graph import document_structure, entity_registry
from pheasant.graph.document_structure import STEP, chunk_node_id, heading_node_id  # noqa: F401
from pheasant.graph.enrichment import (
    ArtifactEnrichment,
    CodeEnrichmentPass,
    MarkdownDocumentEnrichmentPass,
    resolve_cross_source_edges,
)
from pheasant.graph.media_links import MEDIA_NODE_TYPES, resolve_image_edges
from pheasant.graph.okf import artifact_attrs as okf_artifact_attrs
from pheasant.graph.provenance import NEXT_CHUNK
from pheasant.graph.retraction import (
    RESOLUTION_PASSES,
    drop_embeds,
    drop_stale_chunks,
    remove_vanished_artifacts,
    retract_resolutions,
    retract_stale_enrichment,
)
from pheasant.graph.simple import SimpleMultiDiGraph
from pheasant.ingestion.content_types import ARTIFACT_TYPES
from pheasant.ingestion.pipeline import ParsedArtifact, utc_now
from pheasant.sync.pacing import serve_yield

logger = logging.getLogger(__name__)


def _same_content(existing: dict, candidate: dict) -> bool:
    return {key: value for key, value in existing.items() if key != "updated_at"} == {
        key: value for key, value in candidate.items() if key != "updated_at"
    }


class GraphBuilder:
    def __init__(self, config: PheasantConfig):
        self.config = config
        self.graph = SimpleMultiDiGraph()
        self.kb_id = config.knowledge_base_id
        self._detached: set[str] = set()
        self._canonical_candidates: set[str] = set()
        self.upsert_node(self.kb_id, "knowledge_base", self.kb_id, {})
        self.enrichment_passes = [
            CodeEnrichmentPass(),
            MarkdownDocumentEnrichmentPass(),
        ]

    def upsert_node(self, node_id: str, node_type: str, label: str, attrs: dict) -> None:
        now = utc_now()
        existing = dict(self.graph.nodes[node_id]) if self.graph.has_node(node_id) else None
        merged = {
            "id": node_id,
            "type": node_type,
            "label": label,
            "created_at": (existing or {}).get("created_at", now),
            "knowledge_base_id": self.kb_id,
            **attrs,
        }
        if existing is not None and _same_content(existing, {**existing, **merged}):
            merged["updated_at"] = existing.get("updated_at", now)
        else:
            merged["updated_at"] = now
        self.graph.add_node(node_id, **merged)

    def upsert_edge(
        self,
        source: str,
        target: str,
        edge_type: str,
        attrs: dict | None = None,
    ) -> None:
        attrs = attrs or {}
        for _key, data in self.graph.get_edge_data(source, target, default={}).items():
            if data.get("type") == edge_type:
                before = dict(data)
                data.update(attrs)
                if _same_content(before, data):
                    data["updated_at"] = before.get("updated_at", before.get("created_at"))
                else:
                    data["updated_at"] = utc_now()
                    self.graph.touch_edge(source, target)
                return
        self.graph.add_edge(
            source,
            target,
            type=edge_type,
            created_at=utc_now(),
            confidence=attrs.pop("confidence", 1.0),
            **attrs,
        )

    def add_source(self, source: SourceConfig) -> str:
        node_id = f"source:{self.kb_id}:{source.name}"
        source_type = source.type.value
        self.upsert_node(
            node_id,
            "source",
            source.name,
            {
                "source_id": source.name,
                "source_type": source_type,
                "path": str(source.path),
            },
        )
        self.upsert_edge(self.kb_id, node_id, "contains", {"source_id": source.name})
        self.add_source_type(source_type, node_id, source.name)
        return node_id

    def add_source_type(self, source_type: str, source_node: str, source_id: str) -> str:
        node_id = f"source_type:{self.kb_id}:{source_type}"
        self.upsert_node(
            node_id,
            "source_type",
            source_type,
            {"source_type": source_type},
        )
        self.upsert_edge(self.kb_id, node_id, "contains", {"source_type": source_type})
        self.upsert_edge(node_id, source_node, "contains", {"source_id": source_id})
        return node_id

    def add_directory_chain(
        self, source: SourceConfig, relative_path: str, branch: str | None
    ) -> str:
        source_node = self.add_source(source)
        parent = source_node
        parts = [part for part in relative_path.replace("\\", "/").split("/")[:-1] if part]
        prefix: list[str] = []
        for depth, part in enumerate(parts, start=1):
            prefix.append(part)
            relative = "/".join(prefix)
            node_id = f"directory:{source.name}:{relative}:branch={branch or 'none'}"
            self.upsert_node(
                node_id,
                "directory",
                part,
                {
                    "source_id": source.name,
                    "relative_path": relative,
                    "path": str(source.path / relative),
                    "depth": depth,
                    "provenance": {
                        "path": str(source.path / relative),
                        "relative_path": relative,
                        "git_branch": branch,
                    },
                },
            )
            self.upsert_edge(parent, node_id, "contains", {"source_id": source.name})
            parent = node_id
        return parent

    def add_artifact(
        self,
        source: SourceConfig,
        artifact: ParsedArtifact,
    ) -> ArtifactEnrichment:
        steps = self.artifact_steps(source, artifact)
        while True:
            try:
                next(steps)
            except StopIteration as finished:
                return finished.value

    def documents_steps(
        self,
        source: SourceConfig,
        artifacts: list[ParsedArtifact],
        enrichments: list[ArtifactEnrichment],
    ) -> Generator[None, None, None]:
        document_structure.prefetch_documents(self, source, artifacts, enrichments)
        for artifact, enrichment in zip(artifacts, enrichments, strict=True):
            yield
            yield from self.artifact_steps(source, artifact, enrichment)

    def artifact_steps(
        self,
        source: SourceConfig,
        artifact: ParsedArtifact,
        enrichment: ArtifactEnrichment | None = None,
    ) -> Generator[None, None, ArtifactEnrichment]:
        known = self.graph.has_node(artifact.id)
        source_node = self.add_source(source)
        parent_node = self.add_directory_chain(source, artifact.relative_path, artifact.git_branch)
        enrichment = enrichment or self.enrich_artifact(source, artifact)
        plan = getattr(artifact, "chunk_plan", None)
        self.upsert_node(
            artifact.id,
            artifact.type,
            artifact.relative_path,
            {
                **({"chunk_plan": plan} if plan else {}),
                **okf_artifact_attrs(self.graph, artifact),
                "source_id": source.name,
                "hash": f"sha256:{artifact.sha256}",
                "path": str(artifact.path),
                "relative_path": artifact.relative_path,
                "size_bytes": artifact.size_bytes,
                "git_branch": artifact.git_branch,
                "git_commit": artifact.git_commit,
                "concept_terms": sorted(enrichment.concept_terms),
                "provenance": {
                    "path": str(artifact.path),
                    "relative_path": artifact.relative_path,
                    "git_branch": artifact.git_branch,
                    "git_commit": artifact.git_commit,
                },
            },
        )
        self.upsert_edge(source_node, artifact.id, "indexes", {"source_id": source.name})
        self.upsert_edge(parent_node, artifact.id, "contains", {"source_id": source.name})
        chunk_ids = [chunk_node_id(source.name, artifact.relative_path, c) for c in artifact.chunks]
        yield from document_structure.prefetch(self, source, artifact, chunk_ids, known)
        current_chunks: set[str] = set(chunk_ids)
        for position, (chunk, chunk_id) in enumerate(
            zip(artifact.chunks, chunk_ids, strict=True), start=1
        ):
            if position % STEP == 0:
                yield
            self.upsert_node(
                chunk_id,
                "chunk",
                f"{artifact.relative_path}#{chunk.index}",
                {
                    "source_id": source.name,
                    "artifact_id": artifact.id,
                    "chunk_index": chunk.index,
                    "start_line": chunk.start_line,
                    "end_line": chunk.end_line,
                    **(
                        {"page_start": chunk.page_start, "page_end": chunk.page_end}
                        if chunk.page_start is not None
                        else {}
                    ),
                    "text_hash": chunk.text_hash,
                    "summary": chunk.text[:180],
                    "token_estimate": chunk.token_estimate,
                },
            )
            self.upsert_edge(artifact.id, chunk_id, "has_chunk", {"source_id": source.name})
        for position, current in enumerate(chunk_ids[:-1], start=1):
            if position % STEP == 0:
                yield
            self.upsert_edge(current, chunk_ids[position], NEXT_CHUNK, {"source_id": source.name})
        drop_stale_chunks(self.graph, artifact.id, current_chunks)
        yield from document_structure.heading_steps(self, source, artifact, chunk_ids)
        if extension := extension_sources().get(source.type.value):
            from pheasant.graph.extension_provenance import attach

            if extension.provenance is not None:
                attach(self, artifact, extension.provenance)
        drop_embeds(self.graph, artifact.id)
        self._detached |= retract_stale_enrichment(self.graph, artifact.id, enrichment)
        self._detached.difference_update(node.id for node in enrichment.nodes)
        yield from self.enrichment_steps(enrichment)
        return enrichment

    def add_memory_edges(self, state: Any, max_targets: int | None = None) -> dict[str, Any]:
        from pheasant.artifacts.bridge import (
            ABOUT_EDGE,
            DEFAULT_MAX_TARGETS,
            SUBSUMES_EDGE,
            resolve_bridges,
            subsumes_edges,
            supersedes_edges,
        )

        report = {
            "records": 0,
            "about": 0,
            "supersedes": 0,
            "subsumes": 0,
            "unbridged": [],
            "by_signal": {},
        }
        records = self._memory_rows(state)
        if not records:
            return report
        report["records"] = len(records)

        for newer, older in supersedes_edges(records):
            self.upsert_edge(newer, older, "supersedes", {"enrichment_pass": "memory_bridge"})
            report["supersedes"] += 1

        for canonical, member in subsumes_edges(records):
            self.upsert_edge(canonical, member, SUBSUMES_EDGE, {"enrichment_pass": "memory_bridge"})
            report["subsumes"] += 1

        inputs = self._bridge_inputs(state, records)
        edges, unbridged = resolve_bridges(
            inputs, max_targets if max_targets is not None else DEFAULT_MAX_TARGETS
        )
        for edge in edges:
            self.upsert_edge(
                edge.artifact_id,
                edge.target_id,
                ABOUT_EDGE,
                {
                    "record_id": edge.record_id,
                    "match_signal": edge.signal,
                    "matched": edge.matched,
                    "confidence": edge.confidence,
                    "enrichment_pass": "memory_bridge",
                },
            )
            report["by_signal"][edge.signal] = report["by_signal"].get(edge.signal, 0) + 1
        report["about"] = len(edges)
        report["unbridged"] = unbridged
        return report

    @staticmethod
    def _memory_rows(state: Any) -> list[dict[str, Any]]:
        try:
            rows = state.rows(
                "SELECT record_id, artifact_id, source_id, supersedes, subsumed_by "
                "FROM memory_records"
            )
        except Exception:
            try:
                rows = state.rows(
                    "SELECT record_id, artifact_id, source_id, supersedes FROM memory_records"
                )
            except Exception:  # pragma: no cover - state store older than 33.5
                return []
        return [dict(row) for row in rows]

    def _bridge_inputs(self, state: Any, records: list[dict[str, Any]]) -> Any:
        if getattr(self.graph, "is_row_working_set", False):
            from pheasant.graph.row_enrichment import memory_inputs

            return memory_inputs(self, state, records)
        from pheasant.artifacts.bridge import BridgeInputs, normalize_label

        memory_sources = {str(row.get("source_id") or "") for row in records}
        memory_artifacts = {str(row.get("artifact_id") or "") for row in records}

        texts: dict[str, str] = {}
        placeholders = ",".join("?" for _ in memory_sources)
        for row in state.rows(
            "SELECT artifact_id, GROUP_CONCAT(text, ' ') AS body FROM chunks "
            f"WHERE source_id IN ({placeholders}) GROUP BY artifact_id",
            tuple(memory_sources),
        ):
            texts[str(row["artifact_id"])] = str(row["body"] or "")

        symbols: dict[str, list[str]] = {}
        for row in state.rows(
            "SELECT name, qualified_name, artifact_id FROM symbols "
            f"WHERE source_id NOT IN ({placeholders})",
            tuple(memory_sources),
        ):
            for value in (row["name"], row["qualified_name"]):
                if value:
                    symbols.setdefault(str(value).lower(), []).append(str(row["artifact_id"]))

        headings: dict[str, list[str]] = {}
        entities: dict[str, list[str]] = {}
        referenced: dict[str, list[str]] = {}
        candidate_targets: dict[str, list[str]] = {}
        with self.graph.reading():
            for node_id, attrs in self.graph.iter_nodes():
                node_type = attrs.get("type")
                if attrs.get("source_id") in memory_sources:
                    continue
                if node_type == "heading":
                    key = normalize_label(attrs.get("title") or attrs.get("label") or "")
                    if key:
                        headings.setdefault(key, []).append(node_id)
                elif node_type == "entity":
                    key = normalize_label(attrs.get("label") or "")
                    if key:
                        entities.setdefault(key, []).append(node_id)
            for (source, target), edge_map in self.graph.iter_edges():
                if source not in memory_artifacts:
                    continue
                for data in edge_map.values():
                    if data.get("type") not in {"references", "imports"}:
                        continue
                    candidate_targets.setdefault(source, []).append(target)
                    break
            nodes = self.graph.node_map()
            for source, targets in candidate_targets.items():
                for target in targets:
                    if (nodes.get(target) or {}).get("type") in ARTIFACT_TYPES:
                        referenced.setdefault(source, []).append(target)

        return BridgeInputs(
            records=records,
            texts=texts,
            symbols={key: sorted(set(value)) for key, value in symbols.items()},
            headings={key: sorted(set(value)) for key, value in headings.items()},
            entities={key: sorted(set(value)) for key, value in entities.items()},
            referenced={key: sorted(set(value)) for key, value in referenced.items()},
        )

    def add_headings(
        self,
        source: SourceConfig,
        artifact: ParsedArtifact,
        chunk_ids: list[str] | None = None,
    ) -> int:
        steps = document_structure.heading_steps(self, source, artifact, chunk_ids)
        while True:
            try:
                next(steps)
            except StopIteration as finished:
                return finished.value

    def enrich_artifact(
        self,
        source: SourceConfig,
        artifact: ParsedArtifact,
    ) -> ArtifactEnrichment:
        enrichment = ArtifactEnrichment()
        for enrichment_pass in self.enrichment_passes:
            enrichment.extend(enrichment_pass.run(self.kb_id, source, artifact))
        return enrichment

    def apply_enrichment(self, enrichment: ArtifactEnrichment) -> None:
        for _step in self.enrichment_steps(enrichment):
            pass

    def enrichment_steps(self, enrichment: ArtifactEnrichment) -> Generator[None, None, None]:
        rows = getattr(self.graph, "is_row_working_set", False)
        for start in range(0, len(enrichment.nodes), STEP):
            if start:
                yield
            nodes = enrichment.nodes[start : start + STEP]
            if rows:
                self.graph.prefetch_nodes([node.id for node in nodes])
            for node in nodes:
                self.upsert_node(node.id, node.type, node.label, node.attrs)
        for start in range(0, len(enrichment.edges), STEP):
            yield
            edges = enrichment.edges[start : start + STEP]
            if rows:
                self.graph.prefetch_pairs((edge.source, edge.target) for edge in edges)
            for edge in edges:
                self.upsert_edge(edge.source, edge.target, edge.type, edge.attrs)

    def add_similarity_edges(
        self,
        source_name: str | None = None,
        changed_ids: set[str] | None = None,
    ) -> None:
        return

    def add_cross_source_edges(self) -> int:
        if getattr(self.graph, "is_row_working_set", False):
            from pheasant.graph.row_enrichment import cross_source

            return cross_source(self)
        ref_edges: list[tuple[str, str, str, str | None]] = []
        media: list[tuple[str, dict[str, Any]]] = []
        referrers: dict[str, dict[str, Any]] = {}
        ext_nodes: dict[str, dict[str, Any]] = {}
        image_edges: list[tuple[str, str]] = []
        nodes: list[tuple[str, dict[str, Any]]] = []
        detached, self._detached = self._detached, set()
        still_linked: set[str] = set()
        targets = ARTIFACT_TYPES | MEDIA_NODE_TYPES
        previous = set()
        with self.graph.reading():
            for node_id, attrs in self.graph.iter_nodes():
                node_type = attrs.get("type")
                if node_type == "external_reference" or node_type in ARTIFACT_TYPES:
                    nodes.append((node_id, dict(attrs)))
                elif node_type in MEDIA_NODE_TYPES:
                    media.append((node_id, dict(attrs)))
            node_map = self.graph.node_map()
            for (source, target), edge_map in self.graph.iter_edges():
                if detached and target in detached:
                    still_linked.add(target)
                target_attrs = node_map.get(target)
                if not target_attrs or target_attrs.get("type") != "external_reference":
                    if target_attrs and target_attrs.get("type") in targets:
                        for data in edge_map.values():
                            if data.get("enrichment_pass") in RESOLUTION_PASSES:
                                previous.add((source, target, data["type"]))
                    continue
                for data in edge_map.values():
                    edge_type = data.get("type")
                    if edge_type == "embeds":
                        image_edges.append((source, target))
                        continue
                    if edge_type not in {"imports", "references"}:
                        continue
                    ref_edges.append((source, target, edge_type, data.get("reference_type")))
            if image_edges and media:
                for source, target in image_edges:
                    ext_nodes[target] = dict(node_map.get(target) or {})
                    referrers[source] = dict(node_map.get(source) or {})
        orphans = detached - still_linked
        if orphans:
            entity_registry.note_removed(self, orphans)
            self.graph.remove_nodes_from(orphans)
            nodes = [(node_id, attrs) for node_id, attrs in nodes if node_id not in orphans]
        resolved = self._resolve_cross_source_edges(nodes, ref_edges)
        if image_edges and media:
            resolved += resolve_image_edges(referrers, media, ext_nodes, image_edges)
        retract_resolutions(self.graph, previous, resolved)
        for index, edge in enumerate(resolved):
            self.upsert_edge(edge.source, edge.target, edge.type, dict(edge.attrs))
            if index % 500 == 499:
                serve_yield()
        return len(resolved)

    def _resolve_cross_source_edges(
        self,
        nodes: list[tuple[str, dict[str, Any]]],
        ref_edges: list[tuple[str, str, str, str | None]],
    ) -> list[Any]:
        if not self.config.graph.wasm_cross_source_resolution:
            return resolve_cross_source_edges(nodes, ref_edges)
        try:
            from pheasant.sandbox.accel import resolve_cross_source_edges_wasm

            return resolve_cross_source_edges_wasm(nodes, ref_edges)
        except Exception:
            logger.warning(
                "WASM cross-source resolution failed; falling back to pure Python", exc_info=True
            )
            return resolve_cross_source_edges(nodes, ref_edges)

    def remove_source_content(self, source_name: str) -> None:
        source_node = f"source:{self.kb_id}:{source_name}"
        by_source = getattr(self.graph, "source_node_ids", None)
        if by_source is not None:
            nodes = [*by_source(source_name), source_node]
        else:
            with self.graph.reading():
                nodes = [
                    node_id
                    for node_id, attrs in self.graph.iter_nodes()
                    if attrs.get("source_id") == source_name or node_id == source_node
                ]
        self.graph.remove_nodes_from(nodes)
        self.prune_orphan_source_type_hubs()

    def prune_orphan_source_type_hubs(self) -> int:
        typed = getattr(self.graph, "typed_nodes", None)
        with self.graph.reading():
            active_types: set[str] = set()
            hubs: list[tuple[str, str | None]] = []
            candidates = (
                typed({"source", "source_type"}) if typed is not None else self.graph.iter_nodes()
            )
            for node_id, attrs in candidates:
                node_type = attrs.get("type")
                source_type = attrs.get("source_type")
                if node_type == "source" and source_type:
                    active_types.add(str(source_type))
                elif node_type == "source_type":
                    hubs.append((node_id, str(source_type) if source_type else None))
            orphans = [node_id for node_id, source_type in hubs if source_type not in active_types]
        self.graph.remove_nodes_from(orphans)
        return len(orphans)

    def remove_vanished_artifacts(
        self, source_name: str, vanished: list[tuple[str, str, str | None]]
    ) -> None:
        self._detached |= remove_vanished_artifacts(self.graph, source_name, vanished)

    def remove_artifact_nodes(self, artifact_ids: list[str]) -> None:
        ids = set(artifact_ids)
        if not ids:
            return
        with self.graph.reading():
            nodes = [
                node_id
                for node_id, attrs in self.graph.iter_nodes()
                if node_id in ids or attrs.get("artifact_id") in ids
            ]
        self.graph.remove_nodes_from(nodes)


def _batches(items: list[str], size: int):
    for start in range(0, len(items), size):
        yield items[start : start + size]
