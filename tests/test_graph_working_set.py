from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.graph.builder import GraphBuilder
from pheasant.graph.simple import SimpleMultiDiGraph
from pheasant.ingestion.content_types import ARTIFACT_TYPES
from pheasant.sync.engine import SyncEngine

KB = "workingset"


def _config(tmp_path: Path, *, files: int = 6) -> PheasantConfig:
    workspace = tmp_path / "ws"
    workspace.mkdir(parents=True, exist_ok=True)
    for index in range(files):
        (workspace / f"note-{index}.md").write_text(
            f"# Note {index}\n\n## Gateway\n\n"
            f"The gateway rotates credentials nightly. Marker{index} is unique.\n\n"
            f"See [next](note-{(index + 1) % files}.md).\n",
            encoding="utf-8",
        )
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": KB,
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "server": {"host": "127.0.0.1"},
            "storage": {"graph_snapshots": False},
            "sources": [
                {
                    "name": "docs",
                    "type": "markdown_folder",
                    "path": str(workspace),
                    "include": ["**/*.md"],
                }
            ],
        }
    )


class _CountingGraph(SimpleMultiDiGraph):
    def __init__(self) -> None:
        super().__init__()
        self.snapshots = 0

    def nodes(self, data: bool = False):  # type: ignore[override]
        self.snapshots += 1
        return super().nodes(data=data)


def _populate(graph: SimpleMultiDiGraph, artifacts: int = 40) -> None:
    for index in range(artifacts):
        path = f"src/file_{index}.md"
        artifact = f"file:docs:{path}:branch=none"
        graph.add_node(
            artifact,
            id=artifact,
            type="markdown_note",
            label=path,
            relative_path=path,
            source_id="docs",
        )
        for chunk in range(9):
            chunk_id = f"chunk:docs:{path}:{chunk}"
            graph.add_node(
                chunk_id, id=chunk_id, type="chunk", label=f"{path}#{chunk}", source_id="docs"
            )
            graph.add_edge(artifact, chunk_id, type="has_chunk")
        external = f"external:docs:{path}:ref"
        graph.add_node(
            external,
            id=external,
            type="external_reference",
            label="ref",
            source_id="docs",
            reference=f"src/file_{(index + 1) % artifacts}.md",
        )
        graph.add_edge(artifact, external, type="references", reference_type="document_link")


def test_cross_source_resolution_only_materializes_what_it_reads() -> None:
    config = PheasantConfig.model_validate({"pheasant": {"name": KB}})
    builder = GraphBuilder(config)
    _populate(builder.graph)

    handed: list[list[tuple[str, dict[str, Any]]]] = []
    original = builder._resolve_cross_source_edges

    def spy(nodes, ref_edges):
        handed.append(list(nodes))
        return original(nodes, ref_edges)

    builder._resolve_cross_source_edges = spy  # type: ignore[method-assign]
    builder.add_cross_source_edges()

    assert handed, "the pass did not reach the resolver at all"
    passed = handed[0]
    total = builder.graph.number_of_nodes()
    kinds = {attrs.get("type") for _node_id, attrs in passed}
    assert kinds <= {"external_reference", *ARTIFACT_TYPES}, (
        f"the resolver was handed node types it does not read: {kinds}"
    )
    assert "chunk" not in kinds, "chunks are 55% of a real graph and are never read here"
    assert len(passed) < total / 2, (
        f"{len(passed)} of {total} nodes materialized; the projection is not narrowing"
    )


def test_the_memory_bridge_does_not_build_a_type_map_of_the_whole_graph(
    tmp_path: Path,
) -> None:
    engine = SyncEngine(_config(tmp_path))
    try:
        engine.sync_source("docs", "full")
        report = engine.graph_builder.add_memory_edges(engine.state)
    finally:
        engine.close()

    assert isinstance(report, dict)
    assert report.get("about", 0) == 0


def test_removal_does_not_snapshot_the_whole_graph() -> None:
    config = PheasantConfig.model_validate({"pheasant": {"name": KB}})
    builder = GraphBuilder(config)
    builder.graph = _CountingGraph()
    _populate(builder.graph)
    before = builder.graph.number_of_nodes()

    builder.remove_artifact_nodes(["file:docs:src/file_0.md:branch=none"])
    builder.remove_source_content("docs")

    assert builder.graph.snapshots == 0, "removal materialized the whole graph before filtering it"
    assert builder.graph.number_of_nodes() < before, "the removal removed nothing"


def test_removing_a_source_still_removes_all_of_it() -> None:
    config = PheasantConfig.model_validate({"pheasant": {"name": KB}})
    builder = GraphBuilder(config)
    _populate(builder.graph)
    source_node = f"source:{builder.kb_id}:docs"
    builder.graph.add_node(source_node, id=source_node, type="source", label="docs")

    builder.remove_source_content("docs")

    survivors = {node_id: attrs for node_id, attrs in builder.graph.iter_nodes()}
    assert not [
        node_id for node_id, attrs in survivors.items() if attrs.get("source_id") == "docs"
    ], "a node from the removed source survived"
    assert source_node not in survivors, "the source's own node survived"
    assert builder.graph.number_of_edges() == 0, "an edge on a removed node survived"
    assert set(survivors) == {builder.kb_id}


def test_removing_the_last_source_prunes_its_type_hub() -> None:
    config = PheasantConfig.model_validate(
        {
            "pheasant": {"name": KB},
            "sources": [
                {"name": "notes-a", "type": "markdown_folder", "path": "."},
                {"name": "notes-b", "type": "markdown_folder", "path": "."},
                {"name": "docs", "type": "document_folder", "path": "."},
            ],
        }
    )
    builder = GraphBuilder(config)
    for source in config.sources:
        builder.add_source(source)

    markdown_hub = f"source_type:{builder.kb_id}:markdown_folder"
    document_hub = f"source_type:{builder.kb_id}:document_folder"
    builder.remove_source_content("notes-a")
    assert builder.graph.has_node(markdown_hub), "the other Markdown source still needs its hub"

    builder.remove_source_content("notes-b")
    assert not builder.graph.has_node(markdown_hub), "the last source left an orphaned type hub"
    assert builder.graph.has_node(document_hub), "a different source type must not be pruned"

    builder.remove_source_content("docs")
    assert not builder.graph.has_node(document_hub)
    assert set(node_id for node_id, _attrs in builder.graph.iter_nodes()) == {builder.kb_id}


def test_removing_an_artifact_takes_its_derived_nodes_and_edges() -> None:
    config = PheasantConfig.model_validate({"pheasant": {"name": KB}})
    builder = GraphBuilder(config)
    _populate(builder.graph, artifacts=3)
    artifact = "file:docs:src/file_1.md:branch=none"
    before_edges = builder.graph.number_of_edges()

    builder.remove_artifact_nodes([artifact])

    assert not builder.graph.has_node(artifact)
    assert builder.graph.number_of_edges() < before_edges
    for (source, target), _edge_map in builder.graph.iter_edges():
        assert source != artifact and target != artifact, "a dangling edge survived"


def test_the_similarity_pass_is_retired_and_stays_retired() -> None:
    config = PheasantConfig.model_validate({"pheasant": {"name": KB}})
    builder = GraphBuilder(config)
    _populate(builder.graph)
    before = builder.graph.number_of_edges()

    builder.add_similarity_edges()
    builder.add_similarity_edges("docs", changed_ids={"file:docs:src/file_0.md:branch=none"})

    assert builder.graph.number_of_edges() == before
    assert not any(
        attrs.get("type") == "similar_to"
        for _pair, edge_map in builder.graph.iter_edges()
        for attrs in edge_map.values()
    )


def test_no_node_carries_a_concept_term(tmp_path: Path) -> None:
    engine = SyncEngine(_config(tmp_path))
    try:
        engine.sync_source("docs", "full")
        graph = engine.graph_builder.graph
        assert graph.number_of_nodes() > 1, "the fixture indexed nothing"
        carriers = [node_id for node_id, attrs in graph.iter_nodes() if attrs.get("concept_terms")]
    finally:
        engine.close()

    assert not carriers, (
        f"{len(carriers)} nodes carry concept_terms; the similarity pass is no longer dead "
        "and its no-op is now dropping edges"
    )


@pytest.mark.parametrize("index", ["idx_graph_nodes_type", "idx_graph_nodes_source"])
def test_the_graph_node_indexes_exist(tmp_path: Path, index: str) -> None:
    engine = SyncEngine(_config(tmp_path))
    try:
        rows = engine.state.rows("SELECT indexname FROM pg_indexes WHERE indexname=?", (index,))
    finally:
        engine.close()

    assert rows, f"{index} is missing; the query it covers is a full scan without it"
