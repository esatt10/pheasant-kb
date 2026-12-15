"""A checkpoint writes its own source's delta, not every lane's in flight.

Lanes run several sources' syncs over one working set. A checkpoint used to
write everything pending, so a one-file edit beside a 1,456-file rebuild took
109 s to checkpoint on the hosted region. These hold the split and the one
hazard it opens: a node removal cascades in the store to every edge on that
node, including one another source has already committed.
"""

from __future__ import annotations

import threading
from pathlib import Path

from pheasant.config.schema import PheasantConfig
from pheasant.graph.simple import SimpleMultiDiGraph, writing_source
from pheasant.sync.engine import SyncEngine


def test_a_source_takes_only_its_own_share_of_the_delta():
    graph = SimpleMultiDiGraph()
    with writing_source("small"):
        graph.add_node("file:small:a.md", type="file")
        graph.add_edge("source:small", "file:small:a.md", type="contains")
    with writing_source("big"):
        graph.add_node("file:big:b.md", type="file")
        graph.add_edge("source:big", "file:big:b.md", type="contains")
    graph.add_node("knowledge_base:kb", type="knowledge_base")  # nobody's

    small = graph.graph_delta("small")
    assert {node for node, _ in small["node_upserts"]} == {"file:small:a.md", "knowledge_base:kb"}
    assert {(a, b) for a, b, _seq, _attrs in small["edge_upserts"]} == {
        ("source:small", "file:small:a.md")
    }
    graph.clear_graph_delta(small)

    rest = graph.graph_delta()
    assert {node for node, _ in rest["node_upserts"]} == {"file:big:b.md"}
    assert graph.owes_graph_delta()
    graph.clear_graph_delta(rest)
    assert not graph.owes_graph_delta()


def test_the_search_index_delta_splits_the_same_way():
    graph = SimpleMultiDiGraph()
    with writing_source("small"):
        graph.add_node("file:small:a.md", type="file")
    with writing_source("big"):
        graph.add_node("file:big:b.md", type="file")

    upserts, _removals = graph.take_index_delta("small")
    assert [node for node, _source, _blob in upserts] == ["file:small:a.md"]
    upserts, _removals = graph.take_index_delta()
    assert [node for node, _source, _blob in upserts] == ["file:big:b.md"]


def test_a_removal_carries_the_edges_another_source_drew_to_the_node_since():
    graph = SimpleMultiDiGraph()
    graph.add_node("file:x:n.md", type="file")
    graph.add_node("file:y:m.md", type="file")
    graph.clear_graph_delta(graph.graph_delta())
    with writing_source("x"):  # a full sync drops the node and rebuilds it
        graph.remove_nodes_from(["file:x:n.md"])
        graph.add_node("file:x:n.md", type="file")
    with writing_source("y"):  # meanwhile y links to it
        graph.add_edge("file:y:m.md", "file:x:n.md", type="references")

    y = graph.graph_delta("y")
    assert ("file:y:m.md", "file:x:n.md") in {(a, b) for a, b, _s, _a in y["edge_upserts"]}
    graph.clear_graph_delta(y)
    x = graph.graph_delta("x")
    # x's removal cascades in the store, so the edge y already wrote rides along.
    assert x["node_removals"] == ["file:x:n.md"]
    assert ("file:y:m.md", "file:x:n.md") in {(a, b) for a, b, _s, _a in x["edge_upserts"]}


def _config(root: Path, workspace: Path) -> PheasantConfig:
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "lanes",
                "defaults": "standalone",
                "state_path": str(root),
                "workspace_root": str(workspace),
                "exports_path": str(root / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "sources": [
                {"name": name, "type": "document_folder", "path": str(workspace / name)}
                for name in ("small", "big")
            ],
        }
    )


def test_a_checkpoint_beside_another_sources_sync_writes_its_own_rows_only(tmp_path):
    workspace = tmp_path / "ws"
    for name, count in (("small", 1), ("big", 12)):
        (workspace / name).mkdir(parents=True)
        for index in range(count):
            (workspace / name / f"doc{index}.md").write_text(
                f"# {name} {index}\n\nLinks to [other](doc0.md).\n", encoding="utf-8"
            )
    engine = SyncEngine(_config(tmp_path / "state", workspace))
    try:
        engine.sync_source("small", "incremental")
        engine.sync_source("big", "incremental")
        kb = engine.config.knowledge_base_id
        before = set(dict(engine.graph_store.rows.iter_nodes(kb)))
        # big's rebuild is in memory, not yet saved, when small's edit commits.
        graph = engine.graph_builder.graph
        with writing_source("big"):
            graph.add_node("file:big:pending.md", type="file", source_id="big")
        written: list[dict] = []
        apply = engine.graph_store.rows.apply_delta

        def recording(kb_id, **delta):
            written.append(delta)
            return apply(kb_id, **delta)

        engine.graph_store.rows.apply_delta = recording
        (workspace / "small" / "doc0.md").write_text("# small 0\n\nEdited.\n", encoding="utf-8")
        engine.sync_source("small", "incremental")
        ids = {node for delta in written for node, _attrs in delta.get("node_upserts", ())}
        assert "file:big:pending.md" not in ids
        assert any(node.startswith("file:small:") for node in ids)
        after = set(dict(engine.graph_store.rows.iter_nodes(kb)))
        assert "file:big:pending.md" not in after
        assert before <= after | {n for n in before if ":small:" in n}
        # And big's share is still owed, then written by its own save.
        assert graph.owes_graph_delta()
        engine.graph_store.rows.apply_delta = apply
        engine.checkpoint_graph()
        assert "file:big:pending.md" in dict(engine.graph_store.rows.iter_nodes(kb))
    finally:
        engine.close()


def test_writes_on_two_threads_are_attributed_to_their_own_source():
    graph = SimpleMultiDiGraph()
    barrier = threading.Barrier(2)

    def write(name: str) -> None:
        with writing_source(name):
            barrier.wait()
            for index in range(200):
                graph.add_node(f"file:{name}:{index}", type="file")

    threads = [threading.Thread(target=write, args=(n,)) for n in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    a = {node for node, _ in graph.graph_delta("a")["node_upserts"]}
    assert len(a) == 200 and all(node.startswith("file:a:") for node in a)
