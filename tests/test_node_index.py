from __future__ import annotations

import contextvars

from pheasant.config.loader import load_config
from pheasant.graph.simple import SimpleMultiDiGraph
from pheasant.search.graph_search import search_graph
from pheasant.search.node_index import NodeIndex
from pheasant.sync.engine import SyncEngine
from tests.conftest import CONFIG_TEMPLATE


def _graph() -> SimpleMultiDiGraph:
    graph = SimpleMultiDiGraph()
    graph.add_node(
        "file:repo:executor.py",
        id="file:repo:executor.py",
        type="file",
        label="workflow/executor.py",
        relative_path="workflow/executor.py",
        source_id="repo",
    )
    graph.add_node(
        "symbol:repo:dispatch",
        id="symbol:repo:dispatch",
        type="symbol",
        label="dispatch",
        source_id="repo",
    )
    graph.add_node(
        "file:other:readme.md",
        id="file:other:readme.md",
        type="markdown_note",
        label="README.md",
        source_id="other",
    )
    return graph


def _render_config(tmp_path, workspace):
    base = tmp_path / "idx"
    for sub in ("state", "vault", "exports"):
        (base / sub).mkdir(parents=True)
    rendered = CONFIG_TEMPLATE.read_text(encoding="utf-8").format(
        workspace_path=workspace.as_posix(),
        state_path=(base / "state").as_posix(),
        exports_path=(base / "exports").as_posix(),
    )
    config_file = base / "pheasant.yaml"
    config_file.write_text(rendered, encoding="utf-8")
    return config_file


def test_indexed_results_are_a_ranked_subset_of_scanning(tmp_path, workspace_copy) -> None:
    engine = SyncEngine(load_config(_render_config(tmp_path, workspace_copy)))
    try:
        engine.graph_builder.graph = _graph()
        engine.rebuild_node_index()

        for query in ("executor", "dispatch", "readme", "workflow", "nothing-matches-this"):
            indexed = search_graph(engine.graph_builder.graph, query, node_index=engine.node_index)
            scanned = search_graph(engine.graph_builder.graph, query)
            indexed_ids = [hit["node_id"] for hit in indexed]
            scanned_ids = [hit["node_id"] for hit in scanned]
            assert set(indexed_ids) <= set(scanned_ids), f"index invented a hit for {query!r}"
            shared = [node_id for node_id in scanned_ids if node_id in set(indexed_ids)]
            assert indexed_ids == shared, f"index reordered results for {query!r}"
    finally:
        engine.close()


def test_an_empty_or_missing_index_falls_back_to_scanning(tmp_path, workspace_copy) -> None:
    engine = SyncEngine(load_config(_render_config(tmp_path, workspace_copy)))
    try:
        engine.graph_builder.graph = _graph()
        assert engine.node_index.candidates(["executor"]) is None
        hits = search_graph(engine.graph_builder.graph, "executor", node_index=engine.node_index)
        assert [hit["node_id"] for hit in hits] == ["file:repo:executor.py"]
    finally:
        engine.close()


def test_index_tracks_writes_and_removals(tmp_path, workspace_copy) -> None:
    engine = SyncEngine(load_config(_render_config(tmp_path, workspace_copy)))
    try:
        graph = _graph()
        engine.graph_builder.graph = graph
        engine.rebuild_node_index()

        graph.add_node(
            "symbol:repo:route_message",
            id="symbol:repo:route_message",
            type="symbol",
            label="route_message",
            source_id="repo",
        )
        engine.flush_node_index()
        assert engine.node_index.candidates(["route_message"]) == ["symbol:repo:route_message"]

        graph.remove_nodes_from(["symbol:repo:route_message"])
        engine.flush_node_index()
        assert engine.node_index.candidates(["route_message"]) == []
    finally:
        engine.close()


def test_source_scope_is_honoured(tmp_path, workspace_copy) -> None:
    engine = SyncEngine(load_config(_render_config(tmp_path, workspace_copy)))
    try:
        engine.graph_builder.graph = _graph()
        engine.rebuild_node_index()
        assert engine.node_index.candidates(["readme"], source_name="other") == [
            "file:other:readme.md"
        ]
        assert engine.node_index.candidates(["readme"], source_name="repo") == []
    finally:
        engine.close()


def test_a_real_sync_leaves_the_index_usable(tmp_path, workspace_copy) -> None:
    engine = SyncEngine(load_config(_render_config(tmp_path, workspace_copy)))
    try:
        engine.sync_source("pheasant-repo", "full")
        assert engine.node_index.count() > 0, "sync did not populate the node index"
        candidates = engine.node_index.candidates(["sync"])
        assert candidates, "an indexed term returned no candidates"
        for node_id in candidates:
            assert engine.graph_builder.graph.has_node(node_id), "index names a node that is gone"
    finally:
        engine.close()


def test_index_is_disposable(tmp_path, workspace_copy) -> None:
    engine = SyncEngine(load_config(_render_config(tmp_path, workspace_copy)))
    try:
        engine.sync_source("pheasant-repo", "full")
        with_index = search_graph(engine.graph_builder.graph, "sync", node_index=engine.node_index)
        assert with_index, "indexed search found nothing to begin with"

        with engine.state.conn:
            engine.state.conn.execute("DELETE FROM graph_nodes_fts")
        assert NodeIndex(engine.state).count() == 0

        scanned = search_graph(engine.graph_builder.graph, "sync", node_index=engine.node_index)
        assert scanned, "search stopped working without its cache"
        assert {h["node_id"] for h in with_index} <= {h["node_id"] for h in scanned}

        assert engine.rebuild_node_index() == engine.graph_builder.graph.number_of_nodes()
    finally:
        engine.close()


def _healing_engine(tmp_path):
    from pheasant.config.schema import PheasantConfig
    from pheasant.sync.engine import SyncEngine

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    for n in range(4):
        (corpus / f"note-{n}.md").write_text(
            f"# Note {n}\n\nThe marker{n} word appears here.\n", encoding="utf-8"
        )
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "heal",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path),
                "exports_path": str(tmp_path / "exports"),
            },
            "sources": [
                {
                    "name": "docs",
                    "type": "document_folder",
                    "path": str(corpus),
                    "include": ["**/*.md"],
                }
            ],
        }
    )
    engine = SyncEngine(config)
    engine.sync_source("docs", "full")
    return engine


def _source_nodes(engine) -> set[str]:
    return {
        node_id
        for node_id, source_id, _body in engine.graph_builder.graph.index_rows()
        if source_id == "docs"
    }


def test_a_lost_removal_is_repaired_by_the_next_sync(tmp_path) -> None:
    engine = _healing_engine(tmp_path)
    try:
        graph = engine.graph_builder.graph
        victim = next(n for n in _source_nodes(engine) if n.startswith("chunk:"))
        graph.remove_nodes_from([victim])
        engine.graph_store.save(engine.config.knowledge_base_id, graph)
        graph.take_index_delta()
        assert victim in engine.node_index.ids("docs"), "the fixture did not leave a stale row"

        engine.sync_source("docs", "incremental")
        assert victim not in engine.node_index.ids("docs")
        assert engine.node_index.ids("docs") == _source_nodes(engine)
    finally:
        engine.close()


def test_a_killed_run_is_noticed_and_its_lost_rows_restored(tmp_path) -> None:
    from pheasant.sync.cancellation import SyncRun

    engine = _healing_engine(tmp_path)
    try:
        lost = next(n for n in _source_nodes(engine) if n.startswith("chunk:"))
        engine.node_index.apply([], [lost])
        run = SyncRun(engine.state, "docs")
        dead = contextvars.copy_context()
        dead.run(run.__enter__)
        run._heartbeat.stop()
        dead.run(run._scope.__exit__, None, None, None)

        engine.sync_source("docs", "incremental")
        assert lost in engine.node_index.ids("docs")
        assert engine.node_index.ids("docs") == _source_nodes(engine)
    finally:
        engine.close()


def test_a_source_missing_from_the_index_is_restored_by_an_ordinary_sync(tmp_path) -> None:
    engine = _healing_engine(tmp_path)
    try:
        expected = _source_nodes(engine)
        engine.node_index.apply([], sorted(engine.node_index.ids("docs")))
        assert engine.node_index.ids("docs") == set(), "the fixture left rows behind"

        result = engine.sync_source("docs", "incremental")
        assert result.indexed_artifacts == 0, "the repair needed a change to the source"
        assert engine.node_index.ids("docs") == expected
    finally:
        engine.close()


def test_a_fresh_process_with_nothing_to_change_keeps_every_row(tmp_path) -> None:
    from pheasant.sync.engine import SyncEngine

    first = _healing_engine(tmp_path)
    config = first.config
    expected = first.node_index.ids("docs")
    first.close()
    assert expected

    fresh = SyncEngine(config, defer_persisted_graph_load=True)
    try:
        assert not fresh._graph_loaded, "the fixture loaded the graph up front"
        fresh.sync_source("docs", "incremental")
        assert fresh.node_index.ids("docs") == expected, "a no-change sync removed index rows"
        assert not fresh._graph_loaded, "the reconcile loaded the graph with nothing to add"
    finally:
        fresh.close()


def test_a_clean_run_does_not_walk_the_graph_for_missing_rows(tmp_path, monkeypatch) -> None:
    engine = _healing_engine(tmp_path)
    try:
        walked: list[bool] = []
        graph = engine.graph_builder.graph
        original = graph.index_rows
        monkeypatch.setattr(graph, "index_rows", lambda: walked.append(True) or original())
        engine.sync_source("docs", "incremental")
        assert not walked
    finally:
        engine.close()


def test_one_oversized_node_does_not_lose_the_others(tmp_path, workspace_copy) -> None:
    engine = SyncEngine(load_config(_render_config(tmp_path, workspace_copy)))
    try:
        huge = " ".join(f"w{number:07d}" for number in range(200_000))
        rows = [("n:small", "docs", "retention policy"), ("n:huge", "docs", f"retention {huge}")]
        assert engine.node_index.apply(rows, []) == 2
        assert set(engine.node_index.candidates(["retention"]) or []) >= {"n:small", "n:huge"}
        assert engine.node_index.replace_all(rows) == 2
        assert engine.node_index.ids() == {"n:small", "n:huge"}
    finally:
        engine.close()
