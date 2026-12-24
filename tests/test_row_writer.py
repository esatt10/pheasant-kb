from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.graph.working_set import RowWorkingSet
from pheasant.sync import enrich_passes
from pheasant.sync.engine import SyncEngine


def _config(root: Path, workspace: Path, dsn_env: str | None = None) -> PheasantConfig:
    storage: dict = {"graph_snapshots": False}
    if dsn_env:
        storage["dsn_env"] = dsn_env
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "parity",
                "state_path": str(root),
                "workspace_root": str(workspace),
                "exports_path": str(root / "exports"),
            },
            "storage": storage,
            "sources": [
                {
                    "name": "docs",
                    "type": "repository",
                    "path": str(workspace),
                    "include": ["**/*.py", "**/*.md"],
                }
            ],
        }
    )


def _content(engine):
    def stable(attrs):
        return {k: v for k, v in attrs.items() if k not in {"created_at", "updated_at"}}

    rows, kb = engine.graph_store.rows, engine.config.knowledge_base_id
    return (
        sorted(
            (key, json.dumps(stable(attrs), sort_keys=True)) for key, attrs in rows.iter_nodes(kb)
        ),
        sorted(
            (a, b, json.dumps(stable(attrs), sort_keys=True))
            for (a, b), parallel in rows.iter_edges(kb)
            for attrs in parallel.values()
        ),
    )


@pytest.mark.parametrize("writer", ["resident", "row", "restarted"])
@pytest.mark.parametrize("separate", [False, True], ids=["internal", "cross-source"])
def test_exact_target_retracts_only_the_old_suffix_resolution(tmp_path, writer, separate):
    workspace = tmp_path / "ws"
    (workspace / "nested").mkdir(parents=True)
    (workspace / "nested" / "target.py").write_text("def old(): pass\n")
    config = _config(tmp_path / "state", workspace)
    importer = workspace
    if separate:
        importer = tmp_path / "app"
        importer.mkdir()
        config.sources.append(replace(config.sources[0], name="app", path=importer))
    (importer / "app.py").write_text("import target\n")
    engine = SyncEngine(config, defer_persisted_graph_load=writer != "resident")
    expected = "cross_source_resolution" if separate else "internal_resolution"

    def resolutions():
        return [
            (a, b)
            for a, b, raw in _content(engine)[1]
            if json.loads(raw).get("enrichment_pass") == expected
        ]

    try:
        engine.sync_source("docs", "full")
        if separate:
            engine.sync_source("app", "full")
        [(origin, old)] = resolutions()
        engine.graph_builder.upsert_edge(
            origin, old, "links_to", {"source_id": "app" if separate else "docs"}
        )
        engine.graph_store.save(config.knowledge_base_id, engine.graph_builder.graph)
        if writer == "restarted":
            engine.close()
            engine = SyncEngine(config, defer_persisted_graph_load=True)
        (workspace / "target.py").write_text("def new(): pass\n")
        engine.sync_source("docs", "incremental")
        [(referrer, new)] = resolutions()
        assert referrer == origin and new != old
        assert any(
            (a, b) == (origin, old) and json.loads(raw)["type"] == "links_to"
            for a, b, raw in _content(engine)[1]
        )
        (workspace / "target.py").unlink()
        engine.sync_source("docs", "incremental")
        assert resolutions() == [(origin, old)]
    finally:
        engine.close()


def test_cold_changed_files_match_resident_graph_without_whole_graph_reads(
    tmp_path, monkeypatch, database_variable
):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "app.py").write_text("import target\ndef before():\n    return helper()\n")
    (workspace / "guide.md").write_text("# Gateway\n\nSee [later](later.md).\n")
    resident = SyncEngine(_config(tmp_path / "resident", workspace))
    row = SyncEngine(
        _config(tmp_path / "rows", workspace, database_variable()), defer_persisted_graph_load=True
    )
    catalog_reads = []
    typed_nodes = RowWorkingSet.typed_nodes

    def tracked(graph, types, source_id=None):
        catalog_reads.append(types)
        return typed_nodes(graph, types, source_id)

    monkeypatch.setattr(RowWorkingSet, "typed_nodes", tracked)
    monkeypatch.setattr(row.graph_store, "load", lambda *_: pytest.fail("whole graph loaded"))
    try:
        for engine in (resident, row):
            engine.sync_source("docs", "incremental")
        assert _content(row) == _content(resident)
        first = len(catalog_reads)
        for name in ("iter_nodes", "iter_edges"):
            monkeypatch.setattr(RowWorkingSet, name, lambda *_: pytest.fail("whole graph walked"))
        changes = [
            ("target.py", "def helper():\n    return 1\n"),
            ("later.md", "# Later\n\nA late-arriving link target.\n"),
            ("app.py", "def after():\n    return 2\n"),
        ]
        for name, content in changes:
            (workspace / name).write_text(content)
            for engine in (resident, row):
                engine.sync_source("docs", "incremental")
            assert _content(row) == _content(resident), name
        (workspace / "later.md").unlink()
        for engine in (resident, row):
            engine.sync_source("docs", "incremental")
        assert _content(row) == _content(resident)
        generation = row.graph_store.published_generation("parity")["generation_id"]
        row.reload_graph()
        row.sync_source("docs", "incremental")
        assert row.graph_store.published_generation("parity")["generation_id"] == generation
        assert first <= 3 and len(catalog_reads) == first, "a warm file edit reread the catalogue"
    finally:
        resident.close()
        row.close()


def test_hydration_is_read_only_and_parallel_edges_survive(tmp_path):
    engine = SyncEngine(_config(tmp_path / "state", tmp_path))
    rows = engine.graph_store.rows
    rows.apply_delta(
        "parity",
        node_upserts=[
            ("a", {"id": "a", "type": "entity"}),
            ("b", {"id": "b", "type": "entity"}),
            ("c", {"id": "c", "type": "entity"}),
        ],
        edge_upserts=[("a", "b", 0, {"type": "mentions"}), ("a", "b", 1, {"type": "about"})],
    )
    rows.publish("parity")
    graph = RowWorkingSet(rows, "parity")
    try:
        assert graph.has_node("a")
        assert len(graph.out_edges("a")[0][2]) == 2
        assert not any(graph.graph_delta().values())
        graph.remove_edges_where("a", "b", lambda attrs: attrs["type"] == "mentions")
        engine.graph_store.save("parity", graph)
        persisted = rows.out_edges("parity", ["a"])["a"][0][2]
        assert [a["type"] for a in persisted.values()] == ["about"]
        graph.add_edge("a", "b", type="calls")
        engine.graph_store.save("parity", graph)
        persisted = rows.out_edges("parity", ["a"])["a"][0][2]
        assert {a["type"] for a in persisted.values()} == {"about", "calls"}
        assert graph.release_clean_cache()
        assert not graph._nodes
        assert {node["id"] for node in graph.to_node_link()["nodes"]} == {"a", "b", "c"}
    finally:
        engine.close()


@pytest.mark.parametrize("corpus", ["markdown", "python", "structured", "opaque"])
def test_row_memory_bridging_matches_resident_without_graph_walk(tmp_path, monkeypatch, corpus):
    from pheasant.artifacts.store import MemoryStore
    from pheasant.config.loader import load_config
    from tests.test_memory_graph import _config as memory_config

    path = memory_config(tmp_path, corpus=corpus)
    MemoryStore(tmp_path / "memory").append(
        "See [the runbook](runbook.md). SyncEngine runs the Kestrel Gateway. Term and Termination.",
        scope="org",
    )
    config = load_config(path)
    config.storage.graph_snapshots = False
    resident = SyncEngine(config)
    try:
        resident.sync_source("corpus", "full")
        resident.sync_source("agent-memory", "full")
        expected = _content(resident)
    finally:
        resident.close()
    row = SyncEngine(load_config(path), defer_persisted_graph_load=True)
    row.config.storage.graph_snapshots = False
    monkeypatch.setattr(row.graph_store, "load", lambda *_: pytest.fail("whole graph loaded"))
    for name in ("iter_nodes", "iter_edges"):
        monkeypatch.setattr(RowWorkingSet, name, lambda *_: pytest.fail("whole graph walked"))
    try:
        row._ensure_persisted_graph_loaded()
        report = row.graph_builder.add_memory_edges(row.state)
        assert report["records"] == 1
        row.graph_store.save(row.config.knowledge_base_id, row.graph_builder.graph)
        assert _content(row) == expected
    finally:
        row.close()


def test_returned_failed_result_discards_the_writer(monkeypatch, capsys):
    import io
    import sys
    from types import SimpleNamespace

    from pheasant.sync import writer

    calls = []

    class Engine:
        def __init__(self, *args, **kwargs):
            self.config = SimpleNamespace(
                sync=SimpleNamespace(concurrency=SimpleNamespace(lock_timeout_seconds=0))
            )
            self._graph_loaded = False
            self.graph_builder = SimpleNamespace(graph=SimpleNamespace())

        def apply_index_task(self, *args, **kwargs):
            calls.append("task")
            return SyncResult("docs", 0, 0, 0, 0, "failed", {"error": "read failed"})

        def close(self):
            calls.append("closed")

    from pheasant.sync.engine import SyncResult

    request = {"source": "docs", "payload": {}, "mode": "incremental", "full_scan": False}
    monkeypatch.setattr("pheasant.sync.engine.SyncEngine", Engine)
    monkeypatch.setattr("pheasant.config.loader.load_config", lambda _: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO((json.dumps(request) + "\n") * 2))
    writer.serve("unused.yaml")
    report = json.loads(capsys.readouterr().out)["report"]
    assert report["status"] == "failed"
    assert calls == ["task", "closed"]


@pytest.mark.parametrize("backend", ["postgres"])
def test_a_full_resync_on_the_fleet_writer_keeps_every_edge(tmp_path, backend):
    dsn = os.environ.get("PHEASANT_TEST_POSTGRES_DSN", "").strip()
    if backend == "postgres":
        if not dsn:
            pytest.skip("set PHEASANT_TEST_POSTGRES_DSN to run on Postgres")

    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "app.py").write_text("import target\ndef before():\n    return helper()\n")
    (workspace / "target.py").write_text("def helper():\n    return 1\n")
    (workspace / "guide.md").write_text(
        "# Gateway\n\nThe Gateway talks to SharePoint. See [later](later.md).\n"
    )
    (workspace / "later.md").write_text("# Later\n\nOneDrive and SharePoint.\n")
    config = _config(tmp_path / "rows", workspace)
    if backend == "postgres":
        config.storage.backend = "postgres"
        config.storage.dsn_env = "PHEASANT_DATABASE_URL"
    resident = SyncEngine(_config(tmp_path / "resident", workspace))
    try:
        resident.sync_source("docs", "full")
        resident.sync_source("docs", "full")
        expected = _content(resident)
    finally:
        resident.close()
    for _ in range(2):
        writer = SyncEngine(config, defer_persisted_graph_load=True)
        try:
            writer.sync_source("docs", "full")
        finally:
            writer.close()
    reader = SyncEngine(config, defer_persisted_graph_load=True)
    try:
        kept = _content(reader)
    finally:
        reader.close()
    types = {json.loads(attrs).get("type") for _a, _b, attrs in kept[1]}
    assert {"indexes", "contains", "has_chunk", "mentions"} <= types
    assert kept == expected


def test_a_source_without_okf_output_is_not_walked_document_by_document(
    tmp_path, monkeypatch, database_variable
):
    from pheasant.graph import okf
    from tests.test_okf_bundles import write_bundle

    workspace = tmp_path / "ws"
    workspace.mkdir()
    for index in range(6):
        (workspace / f"note-{index}.md").write_text(f"# Note {index}\n\nSee [next](note-0.md).\n")
    resident = SyncEngine(_config(tmp_path / "resident", workspace))
    row = SyncEngine(
        _config(tmp_path / "rows", workspace, database_variable()), defer_persisted_graph_load=True
    )
    scope = okf.OWNED_SCOPE.format(kb="parity", source="docs")
    walked: list[str] = []
    out_edges = RowWorkingSet.out_edges

    def tracked(graph, node):
        walked.append(node)
        return out_edges(graph, node)

    try:
        for engine in (resident, row):
            engine.sync_source("docs", "incremental")
        assert row.state.get_fingerprint(scope) == okf.OWNS_NOTHING
        assert resident.state.get_fingerprint(scope) is None

        monkeypatch.setattr(RowWorkingSet, "out_edges", tracked)
        (workspace / "note-1.md").write_text("# Note 1\n\nChanged.\n")
        walked.clear()
        read = okf._source_artifacts

        def unread(*_args):
            raise AssertionError("read the source's documents to plan nothing")

        monkeypatch.setattr(okf, "_source_artifacts", unread)
        assert okf.apply_source(row.graph_builder, "docs")["edges"] == 0
        assert walked == [], "walked the source for OKF output"
        monkeypatch.setattr(okf, "_source_artifacts", read)

        write_bundle(workspace / "bundle")
        for engine in (resident, row):
            engine.sync_source("docs", "incremental")
        assert _content(row) == _content(resident)
        assert row.state.get_fingerprint(scope) == okf.OWNS_SOMETHING
        assert any(
            node.startswith("okf_bundle:") for node, _ in row.graph_store.rows.iter_nodes("parity")
        )

        import shutil

        shutil.rmtree(workspace / "bundle")
        for engine in (resident, row):
            engine.sync_source("docs", "incremental")
        assert _content(row) == _content(resident)
        assert row.state.get_fingerprint(scope) == okf.OWNS_NOTHING
        assert not any(
            node.startswith("okf_") for node, _ in row.graph_store.rows.iter_nodes("parity")
        )
        monkeypatch.setattr(okf, "_source_artifacts", unread)
        assert okf.apply_source(row.graph_builder, "docs")["edges"] == 0
    finally:
        resident.close()
        row.close()


def test_a_full_sync_writes_its_graph_in_short_holds(tmp_path, monkeypatch):
    from pheasant.sync import graph_flush

    workspace = tmp_path / "ws"
    workspace.mkdir()
    for index in range(6):
        (workspace / f"mod{index}.py").write_text(
            f"import mod{(index + 1) % 6}\ndef f{index}():\n    return {index}\n"
        )
        (workspace / f"note{index}.md").write_text(f"# Note {index}\n\nSee [mod](mod{index}.py).\n")
    config = _config(tmp_path / "rows", workspace)
    resident = SyncEngine(_config(tmp_path / "resident", workspace))
    try:
        resident.sync_source("docs", "full")
        resident.sync_source("docs", "full")
        expected = _content(resident)
    finally:
        resident.close()
    monkeypatch.setattr(graph_flush, "BATCH", 5)
    holds: list[tuple[int, int]] = []
    for _ in range(2):
        writer = SyncEngine(config, defer_persisted_graph_load=True)
        save = writer.graph_store.save

        def bounded(kb, graph, source=None, *, limit=None, only=None, _writer=writer, _save=save):
            if limit is not None or only is not None:
                holds.append((_writer._sync_mutex._depth, limit if only is None else len(only)))
            return _save(kb, graph, source, limit=limit, only=only)

        writer.graph_store.save = bounded
        writer._INDEX_REBUILD_THRESHOLD = 20
        writer.rebuild_node_index = lambda: pytest.fail("the whole node index was rebuilt")
        try:
            writer.sync_source("docs", "full")
        finally:
            writer.close()
    reader = SyncEngine(config, defer_persisted_graph_load=True)
    try:
        assert _content(reader) == expected
    finally:
        reader.close()
    assert len(holds) >= 4
    assert all(depth == 1 and keys <= 5 for depth, keys in holds), holds


def test_a_commit_waiting_on_a_long_flush_gets_in_between_batches(tmp_path, monkeypatch):
    import threading
    import time

    from pheasant.sync import graph_flush

    workspace = tmp_path / "ws"
    workspace.mkdir()
    for index in range(8):
        (workspace / f"note{index}.md").write_text(f"# Note {index}\n\nText {index}.\n")
    writer = SyncEngine(_config(tmp_path / "rows", workspace), defer_persisted_graph_load=True)
    try:
        writer.sync_source("docs", "full")
        writer.graph_builder.remove_source_content("docs")
        monkeypatch.setattr(graph_flush, "BATCH", 1)
        save = writer.graph_store.save

        def slow(*args, **kwargs):
            time.sleep(0.03)
            return save(*args, **kwargs)

        writer.graph_store.save = slow
        flusher = threading.Thread(target=graph_flush.flush_source, args=(writer, "docs"))
        flusher.start()
        waits = []
        time.sleep(0.05)
        while flusher.is_alive() and len(waits) < 5:
            started = time.monotonic()
            with writer._sync_mutex:
                waits.append(time.monotonic() - started)
            time.sleep(0.02)
        flusher.join()
    finally:
        writer.close()
    assert len(waits) >= 3, waits
    assert max(waits) < 0.5, waits


def test_another_lanes_cross_source_pass_mid_full_sync_keeps_every_import(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    for index in range(6):
        (workspace / f"mod{index}.py").write_text(
            f"import mod{(index + 1) % 6}\ndef f{index}():\n    return {index}\n"
        )
    config = _config(tmp_path / "rows", workspace)
    resident = SyncEngine(_config(tmp_path / "resident", workspace))
    try:
        resident.sync_source("docs", "full")
        resident.sync_source("docs", "full")
        expected = _content(resident)
    finally:
        resident.close()
    for _ in range(2):
        writer = SyncEngine(config, defer_persisted_graph_load=True)
        builder = writer.graph_builder
        add_artifact = builder.add_artifact
        added = []

        def interleaved(*args, _add=add_artifact, _builder=builder, _added=added, **kwargs):
            result = _add(*args, **kwargs)
            _added.append(1)
            if len(_added) in (2, 4):
                _builder.add_cross_source_edges()
            return result

        builder.add_artifact = interleaved
        try:
            writer.sync_source("docs", "full")
        finally:
            writer.close()
    reader = SyncEngine(config, defer_persisted_graph_load=True)
    try:
        kept = _content(reader)
    finally:
        reader.close()
    imports = lambda content: sorted(  # noqa: E731
        (a, b) for a, b, attrs in content[1] if json.loads(attrs).get("type") == "imports"
    )
    assert imports(kept) == imports(expected)
    assert kept == expected


def _long_document(marker: str = "") -> str:
    return "\n\n".join(
        f"# Page {n}\n\nThe Widget Service {n} talks to [other](other{n}.md) and Gateway "
        f"Router {n}{marker}. " + "Plain words follow here. " * 30
        for n in range(40)
    )


def _in_small_pieces(monkeypatch) -> None:
    from pheasant.graph import builder, document_structure
    from pheasant.sync import graph_flush

    monkeypatch.setattr(builder, "STEP", 7)
    monkeypatch.setattr(document_structure, "STEP", 7)
    monkeypatch.setattr(graph_flush, "BATCH", 5)
    monkeypatch.setattr(graph_flush, "HOLD_SECONDS", 0)


def test_a_long_document_commits_in_pieces_and_equals_one_commit(
    tmp_path, monkeypatch, database_variable
):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "llms-full.md").write_text(_long_document())
    resident = SyncEngine(_config(tmp_path / "resident", workspace, database_variable()))
    config = _config(tmp_path / "rows", workspace, database_variable())
    try:
        resident.sync_source("docs", "incremental")
        first = _content(resident)
        _in_small_pieces(monkeypatch)
        holds: list[list[int]] = []
        for marker in ("", " changed"):
            (workspace / "llms-full.md").write_text(_long_document(marker))
            writer = SyncEngine(config, defer_persisted_graph_load=True)
            builder = writer.graph_builder
            upsert = builder.upsert_edge

            def counted(*args, _upsert=upsert, _writer=writer, **kwargs):
                turn = _writer._sync_mutex._turns
                if not holds or holds[-1][0] != turn:
                    holds.append([turn, 0])
                holds[-1][1] += 1
                return _upsert(*args, **kwargs)

            builder.upsert_edge = counted
            try:
                writer.sync_source("docs", "incremental")
            finally:
                writer.close()
            reader = SyncEngine(config, defer_persisted_graph_load=True)
            try:
                if marker:
                    resident.sync_source("docs", "incremental")
                assert _content(reader) == (_content(resident) if marker else first)
            finally:
                reader.close()
    finally:
        resident.close()
    assert len(holds) >= 20
    assert max(count for _turn, count in holds) <= 40, holds


def test_a_new_document_reads_the_graph_in_a_flat_number_of_statements(tmp_path, database_variable):
    counts = []
    for size in (1, 4):
        workspace = tmp_path / f"ws{size}"
        workspace.mkdir()
        text = "\n\n".join(_long_document(f" part{part}") for part in range(size))
        (workspace / "llms-full.md").write_text(text)
        writer = SyncEngine(
            _config(tmp_path / f"rows{size}", workspace, database_variable()),
            defer_persisted_graph_load=True,
        )
        rows = writer.graph_store.rows
        calls: list[int] = []
        for name in ("get_nodes", "out_edges"):

            def counted(*args, _method=getattr(rows, name), _calls=calls, **kwargs):
                _calls.append(1)
                return _method(*args, **kwargs)

            setattr(rows, name, counted)
        try:
            writer.sync_source("docs", "incremental")
        finally:
            writer.close()
        counts.append(len(calls))
    assert counts[1] <= counts[0] + 10, counts


def test_a_document_interrupted_between_pieces_is_finished_by_the_next_sync(
    tmp_path, monkeypatch, database_variable
):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    target = workspace / "llms-full.md"
    target.write_text(_long_document(" before"))
    config = _config(tmp_path / "rows", workspace, database_variable())
    _in_small_pieces(monkeypatch)
    writer = SyncEngine(config, defer_persisted_graph_load=True)
    save, saves = writer.graph_store.save, []

    def dies(*args, **kwargs):
        saves.append(1)
        if len(saves) > 12:
            raise KeyboardInterrupt
        return save(*args, **kwargs)

    writer.graph_store.save = dies
    with pytest.raises(KeyboardInterrupt):
        writer.sync_source("docs", "incremental")
    writer.close()
    target.write_text(_long_document(" after"))
    resident = SyncEngine(_config(tmp_path / "resident", workspace, database_variable()))
    again = SyncEngine(config, defer_persisted_graph_load=True)
    try:
        resident.sync_source("docs", "incremental")
        again.sync_source("docs", "incremental")
    finally:
        again.close()
    reader = SyncEngine(config, defer_persisted_graph_load=True)
    try:
        assert _content(reader) == _content(resident)
    finally:
        reader.close()
        resident.close()


def test_a_large_final_save_writes_only_its_changes_in_short_holds(tmp_path, monkeypatch):
    from pheasant.sync import graph_flush

    workspace = tmp_path / "ws"
    workspace.mkdir()
    for index in range(6):
        (workspace / f"note{index}.md").write_text(f"# Note {index}\n\nRetention Policy {index}.\n")
    writer = SyncEngine(_config(tmp_path / "rows", workspace), defer_persisted_graph_load=True)
    try:
        writer.sync_source("docs", "full")
        monkeypatch.setattr(graph_flush, "BATCH", 5)
        writer._INDEX_REBUILD_THRESHOLD = 3
        writer.rebuild_node_index = lambda: pytest.fail("the whole node index was rebuilt")
        link = enrich_passes.link

        def link_many(engine, source, mode, changed):
            done = link(engine, source, mode, changed)
            for index in range(40):
                engine.graph_builder.upsert_node(
                    f"entity:late{index}", "entity", f"Late {index}", {"source_id": source}
                )
            return done

        monkeypatch.setattr(enrich_passes, "link", link_many)
        held: list[int] = []
        save = writer.graph_store.save

        def measured(kb, graph, source=None, *, limit=None, only=None):
            if limit is None and only is None:
                held.append(len(graph.pending_keys(source)))
            return save(kb, graph, source, limit=limit, only=only)

        writer.graph_store.save = measured
        (workspace / "note0.md").write_text("# Note 0\n\nA new Retention Policy.\n")
        assert writer.sync_source("docs", "incremental").status == "healthy"
        assert held and max(held) <= 5, held
        nodes = {str(r["node_id"]) for r in writer.state.rows("SELECT node_id FROM graph_nodes")}
        assert {f"entity:late{index}" for index in range(40)} <= nodes
        assert writer.node_index.ids() == nodes
        writer.graph_builder.graph.remove_nodes_from([f"entity:late{i}" for i in range(9)])
        writer.flush_node_index()
        assert not {f"entity:late{index}" for index in range(9)} & writer.node_index.ids()
    finally:
        writer.close()
