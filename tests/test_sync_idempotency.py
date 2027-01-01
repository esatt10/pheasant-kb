from __future__ import annotations

import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pheasant.config.loader import load_config
from pheasant.config.schema import DEFAULT_INCLUDES, PheasantConfig
from pheasant.persistence.graph_store import GraphStore
from pheasant.registry.source_registry import SourceRegistry
from pheasant.search.hybrid import HybridSearch
from pheasant.search.text_store import SearchStore
from pheasant.sync import engine as sync_engine_module
from pheasant.sync.engine import SyncEngine
from pheasant.sync.locks import SourceLeaseError
from tests.conftest import make_vector_engine, run_sync, sync_result_counts
from tests.test_private_visibility import region  # noqa: F401


def test_same_process_writers_share_exclusion_through_the_database(loaded_config):
    loaded_config.sync.concurrency.lock_timeout_seconds = 0
    source = "architecture-notes"
    first = SyncEngine(loaded_config)
    second = SyncEngine(loaded_config)
    try:
        with first._source_write_lock(source):
            (first.paths.locks / f"{source}.lock").unlink()
            with pytest.raises(SourceLeaseError, match=source), second._source_write_lock(source):
                pytest.fail("two writers held the same source lease")

        with second._source_write_lock(source):
            pass
    finally:
        second.close()
        first.close()


def test_restarted_row_writer_keeps_unchanged_generation(loaded_config):
    loaded_config.storage.graph_snapshots = False
    engine = SyncEngine(loaded_config, defer_persisted_graph_load=True)
    try:
        engine.sync_source("architecture-notes", "incremental")
        before = engine.graph_store.published_generation(loaded_config.knowledge_base_id)
    finally:
        engine.close()
    restarted = SyncEngine(loaded_config, defer_persisted_graph_load=True)
    try:
        result = restarted.sync_source("architecture-notes", "incremental")
        assert result.indexed_artifacts == 0
        assert (
            restarted.graph_store.published_generation(loaded_config.knowledge_base_id)[
                "generation_id"
            ]
            == before["generation_id"]
        )
    finally:
        restarted.close()


def test_large_edge_checkpoint_keeps_exact_pairs_and_a_stable_generation(loaded_config):
    loaded_config.storage.graph_snapshots = False
    engine = SyncEngine(loaded_config)
    try:
        graph = engine.graph_builder.graph
        kb_id = loaded_config.knowledge_base_id
        graph.add_node("source-000", type="document")
        graph.add_node("target-001-000", type="document")
        graph.add_edge("source-000", "target-001-000", type="references")
        engine._graph_dirty = True
        assert engine.checkpoint_graph()

        for source_index in range(100):
            source = f"source-{source_index:03}"
            graph.add_node(source, type="document")
            for target_index in range(330):
                target = f"target-{source_index:03}-{target_index:03}"
                graph.add_node(target, type="document")
                graph.add_edge(source, target, type="references")
        engine._graph_dirty = True
        assert engine.checkpoint_graph()

        store = engine.graph_store.rows
        assert store.counts(kb_id)[1] == 33_001
        assert store.out_edges(kb_id, ["source-000"], ["target-001-000"])["source-000"]
        generation = store.published_generation(kb_id)["generation_id"]
        graph.touch_edge("source-000", "target-000-000")
        engine._graph_dirty = True
        assert engine.checkpoint_graph()
        assert store.published_generation(kb_id)["generation_id"] == generation
    finally:
        engine.close()


def test_failed_periodic_checkpoint_waits_before_retrying(loaded_config, monkeypatch):
    loaded_config.storage.graph_checkpoint_seconds = 10
    engine = SyncEngine(loaded_config)
    manifest = {"artifacts": {}}
    now = 11.0
    attempts = 0
    save = engine.checkpoint_graph

    def fail_once(source_name=None, manifest=None):
        nonlocal attempts, now
        attempts += 1
        if attempts == 1:
            now += 12
            raise RuntimeError("temporary checkpoint failure")
        return save(source_name, manifest)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(sync_engine_module, "time", SimpleNamespace(monotonic=lambda: now))
            patch.setattr(engine, "_last_checkpoint", 0.0)
            patch.setattr(engine, "checkpoint_graph", fail_once)
            engine._maybe_checkpoint("docs", manifest)
            assert engine._graph_dirty
            now += 9
            engine._maybe_checkpoint("docs", manifest)
            assert attempts == 1
            now += 1
            engine._maybe_checkpoint("docs", manifest)
            assert attempts == 2
            assert not engine._graph_dirty
            assert engine.manifests.load("docs") == manifest
    finally:
        engine.close()


def test_configured_upload_source_keeps_zip_index_across_restart(tmp_path: Path) -> None:
    state_path = tmp_path / "state"
    upload_dir = state_path / "uploads" / "uploads"
    upload_dir.mkdir(parents=True)
    with zipfile.ZipFile(upload_dir / "remarkable.zip", "w") as archive:
        archive.writestr("guide.txt", "A searchable test document inside the uploaded archive.")
    payload = {
        "pheasant": {
            "name": "upload-restart",
            "state_path": str(state_path),
            "workspace_root": str(tmp_path),
            "exports_path": str(tmp_path / "exports"),
        },
        "sources": [{"name": "uploads", "type": "document_folder", "path": str(upload_dir)}],
    }
    first = SyncEngine(PheasantConfig.model_validate(payload))
    try:
        assert first.config.sources[0].include == ["**/*"]
        assert first.sync_source("uploads", "full").indexed_artifacts == 1
    finally:
        first.close()

    reopened = SyncEngine(PheasantConfig.model_validate(payload))
    try:
        assert reopened.config.sources[0].include == ["**/*"]
        assert reopened.sync_source("uploads", "incremental").indexed_artifacts == 0
        assert len(reopened.state.rows("SELECT id FROM artifacts WHERE source_id='uploads'")) == 1
    finally:
        reopened.close()


def test_removed_configured_source_stays_absent_after_restart_until_reregistered(
    tmp_path: Path,
) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "guide.md").write_text("# Guide\n\nRemoval must persist.\n", encoding="utf-8")
    payload = {
        "pheasant": {
            "name": "removal-lifecycle",
            "state_path": str(tmp_path / "state"),
            "workspace_root": str(tmp_path),
            "exports_path": str(tmp_path / "exports"),
        },
        "sources": [
            {
                "name": "guide",
                "type": "document_folder",
                "path": str(corpus),
                "include": ["*.md", "**/*.md"],
            }
        ],
    }
    first = SyncEngine(PheasantConfig.model_validate(payload))
    try:
        assert first.sync_source("guide", "full").indexed_artifacts == 1
        first.remove_source("guide")
        assert first.state.source_removed("guide")
        assert first.state.get_source("guide") is None
        assert first.state.rows("SELECT 1 FROM artifacts WHERE source_id=?", ("guide",)) == []
    finally:
        first.close()

    reopened = SyncEngine(PheasantConfig.model_validate(payload))
    try:
        assert reopened.state.get_source("guide") is None
        assert SourceRegistry(reopened.config, reopened.state).list_sources() == []
        assert reopened.enabled_sources() == []
        with pytest.raises(KeyError, match="Removed source"):
            reopened.sync_source("guide", "full")
        SourceRegistry(reopened.config, reopened.state).register_source(reopened.config.sources[0])
        assert not reopened.state.source_removed("guide")
        assert reopened.sync_source("guide", "full").indexed_artifacts == 1
    finally:
        reopened.close()


def test_fleet_processing_policy_reindexes_once_when_enabled(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "guide.md").write_text(
        "# Guide\n\n## First Section\n"
        + ("A sentence about falcons. " * 200)
        + "\n## Second Section\nA sentence about cranes.\n",
        encoding="utf-8",
    )
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "processing-policy",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path),
                "exports_path": str(tmp_path / "exports"),
            },
            "sources": [{"name": "guide", "type": "document_folder", "path": str(corpus)}],
        }
    )
    engine = SyncEngine(config)
    try:
        assert engine.sync_source("guide", "full").indexed_artifacts == 1
        assert engine.sync_source("guide", "incremental").indexed_artifacts == 0

        config.sync.source_processing.chunk_max_chars = 2000
        config.sync.source_processing.taxonomy_enabled = True
        assert engine.sync_source("guide", "incremental").indexed_artifacts == 1
        chunks = engine.state.rows("SELECT text, heading_path FROM chunks ORDER BY chunk_index", ())
        assert chunks
        assert all(len(row["text"]) <= 2000 for row in chunks)
        assert any(row["heading_path"] for row in chunks)
        assert engine.sync_source("guide", "incremental").indexed_artifacts == 0

        config.sync.source_processing.taxonomy_enabled = False
        assert engine.sync_source("guide", "incremental").indexed_artifacts == 1
        assert engine.sync_source("guide", "incremental").indexed_artifacts == 0
    finally:
        engine.close()


def test_mixed_zip_members_keep_stable_ids_and_searchable_content(tmp_path: Path) -> None:
    from tests.test_document_extraction import HANDBOOK

    archive_path = tmp_path / "bundle.zip"

    def write_archive(note: str) -> None:
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("notes/start.md", f"# Start\n\n{note}\n")
            archive.writestr("docs/handbook.pdf", HANDBOOK.read_bytes())
            archive.writestr("images/diagram.png", b"image-fixture")
            archive.writestr("audio/meeting.mp3", b"audio-fixture")
            archive.writestr("misc/unsupported.dat", b"ignored")
            archive.writestr("../escape.md", b"unsafe")
            archive.writestr("private/answer.md", b"Must not enter the index")

    write_archive("The orchid service is running.")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "zip-acceptance",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path),
                "exports_path": str(tmp_path / "exports"),
            },
            "ingestion": {"extractor": {"provider": "builtin"}},
            "sync": {"concurrency": {"file_executor": "process", "max_parallel_files": 2}},
            "readiness": {"corpus_denylist": ["private/*"]},
            "sources": [
                {
                    "name": "bundle",
                    "type": "single_file",
                    "path": str(archive_path),
                    "include": ["bundle.zip"],
                }
            ],
        }
    )
    engine = SyncEngine(config)
    try:
        first = engine.sync_source("bundle", "full")
        assert first.indexed_artifacts == 4
        assert first.details["refused"][0]["relative_path"] == "bundle.zip/private/answer.md"
        assert engine.extractor is not None
        assert engine.captioner is not None
        assert engine.transcriber is not None
        expected = {
            "bundle.zip/notes/start.md",
            "bundle.zip/docs/handbook.pdf",
            "bundle.zip/images/diagram.png",
            "bundle.zip/audio/meeting.mp3",
        }
        artifact_rows = engine.state.rows(
            "SELECT id, relative_path FROM artifacts WHERE source_id=?", ("bundle",)
        )
        assert {row["relative_path"] for row in artifact_rows} == expected
        ids = {row["relative_path"]: row["id"] for row in artifact_rows}
        assert ids["bundle.zip/notes/start.md"] == (
            "file:bundle:bundle.zip/notes/start.md:branch=none"
        )
        search = HybridSearch(SearchStore(engine.state), vector=None)
        hits = search.search_context(
            config.knowledge_base_id, "ZEBRAFISH", mode="text", max_results=10
        )["results"]
        assert any(hit.get("relative_path") == "bundle.zip/docs/handbook.pdf" for hit in hits)

        again = engine.sync_source("bundle", "incremental")
        assert again.indexed_artifacts == 0
        write_archive("The orchid service was updated.")
        changed = engine.sync_source("bundle", "incremental")
        assert changed.indexed_artifacts == 1
        assert {
            row["relative_path"]: row["id"]
            for row in engine.state.rows(
                "SELECT id, relative_path FROM artifacts WHERE source_id=?", ("bundle",)
            )
        } == ids
    finally:
        engine.close()


def test_full_sync_is_idempotent_for_sample_repository(sync_engine: object) -> None:
    first_result = run_sync(sync_engine, source_name="pheasant-repo", mode="full")
    first_counts = sync_result_counts(first_result, sync_engine)

    second_result = run_sync(sync_engine, source_name="pheasant-repo", mode="full")
    second_counts = sync_result_counts(second_result, sync_engine)

    assert second_counts == first_counts
    assert all(value > 0 for value in second_counts.values())


def test_resync_of_unchanged_content_performs_zero_embedder_calls(tmp_path: Path) -> None:
    engine = make_vector_engine(tmp_path)
    run_sync(engine, source_name="notes", mode="full")
    embedder = engine.vectors.embedder
    store = engine.vectors.store
    assert embedder.texts_embedded > 0
    baseline_calls = embedder.calls
    baseline_count = store.count()

    run_sync(engine, source_name="notes", mode="full")
    assert embedder.calls == baseline_calls
    assert store.count() == baseline_count

    run_sync(engine, source_name="notes", mode="incremental")
    assert embedder.calls == baseline_calls
    assert store.count() == baseline_count


def test_background_embedding_resyncs_to_the_same_vector_state(tmp_path: Path) -> None:
    engine = make_vector_engine(tmp_path)
    engine.vectors.queue_size = 1
    assert engine.vectors.background is True

    def stored_equals_live() -> set[str]:
        live = {str(row["id"]) for row in engine.state.rows("SELECT id FROM chunks")}
        assert engine.vectors.store.existing_ids(sorted(live)) == live
        assert engine.vectors.store.count() == len(live)
        return live

    run_sync(engine, source_name="notes", mode="full")
    first = stored_equals_live()
    calls = engine.vectors.embedder.calls
    run_sync(engine, source_name="notes", mode="full")
    run_sync(engine, source_name="notes", mode="incremental")
    assert stored_equals_live() == first
    assert engine.vectors.embedder.calls == calls

    notes = Path(engine.config.sources[0].path)
    (notes / "kitchen.md").write_text("# Kitchen\n\nRestock the pantry weekly.\n")
    run_sync(engine, source_name="notes", mode="incremental")
    edited = stored_equals_live()
    assert edited != first


def test_thread_and_process_executors_index_the_same_state(tmp_path: Path) -> None:
    docs = tmp_path / "workspace" / "docs"
    docs.mkdir(parents=True)
    for index in range(12):
        (docs / f"note{index:02d}.md").write_text(
            f"# Note {index}\n\nSee [next](note{(index + 1) % 12:02d}.md). text {index}\n"
        )
    (docs / "answer_key.md").write_text("# Answers\n\nnever indexed\n")

    def index_with(executor: str) -> dict[str, object]:
        root = tmp_path / executor
        config = PheasantConfig.model_validate(
            {
                "pheasant": {
                    "name": "executors",
                    "state_path": str(root / "state"),
                    "workspace_root": str(tmp_path / "workspace"),
                    "exports_path": str(root / "exports"),
                },
                "readiness": {"corpus_denylist": ["answer_key.md"]},
                "sync": {"concurrency": {"file_executor": executor, "max_parallel_files": 3}},
                "sources": [{"name": "docs", "type": "markdown_folder", "path": str(docs)}],
            }
        )
        engine = SyncEngine(config)
        try:
            engine.sync_source("docs", "full")
            second = engine.sync_source("docs", "incremental")
            return {
                "artifacts": sorted(
                    str(row["id"]) for row in engine.state.rows("SELECT id FROM artifacts")
                ),
                "chunks": sorted(
                    str(row["id"]) for row in engine.state.rows("SELECT id FROM chunks")
                ),
                "resync_indexed": second.indexed_artifacts,
            }
        finally:
            engine.close()

    thread, process = index_with("thread"), index_with("process")
    assert thread == process
    assert len(thread["artifacts"]) == 12
    assert thread["resync_indexed"] == 0


def test_incremental_noop_does_not_materialize_the_persisted_graph(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = load_config(config_path)
    source = cfg.sources[0]
    writer = SyncEngine(cfg)
    try:
        first = writer.sync_source(source.name, "full")
        expected_counts = (first.graph_nodes, first.graph_edges)
    finally:
        writer.close()

    def unexpected_load(_self: GraphStore, _kb_id: str):
        raise AssertionError("unchanged incremental sync loaded the whole graph")

    monkeypatch.setattr(GraphStore, "load", unexpected_load)
    reader = SyncEngine(cfg, defer_persisted_graph_load=True)
    try:
        reader.ensure_node_index()
        result = reader.sync_source(source.name, "incremental")
    finally:
        reader.close()

    assert result.indexed_artifacts == 0
    assert (result.graph_nodes, result.graph_edges) == expected_counts


def _about_edge_count(tools) -> int:
    graph = tools.engine.graph_builder.graph
    n = 0
    with graph.reading():
        for _endpoints, edge_map in graph.iter_edges():
            n += sum(1 for data in edge_map.values() if data.get("type") == "about")
    return n


def _deferred_enrichment_tools(tmp_path: Path):
    from pheasant.config.loader import load_config
    from pheasant.mcp_server.tools import PheasantTools

    (tmp_path / "corpus").mkdir()
    (tmp_path / "corpus" / "runbook.md").write_text(
        "# Runbook\n\nThe Kestrel Gateway is operated by the Platform Team.\n",
        encoding="utf-8",
    )
    (tmp_path / "memory").mkdir()
    config_path = tmp_path / "pheasant.yaml"
    config_path.write_text(
        f"""pheasant:
  name: deferred-enrich
  state_path: {tmp_path / "state"}
  exports_path: {tmp_path / "exports"}
  workspace_root: {tmp_path}
sync:
  watcher:
    enabled: false
  scheduler:
    enabled: false
sources:
  - name: corpus
    type: document_folder
    path: corpus
    include: ["**/*.md"]
  - name: agent-memory
    type: memory
    path: memory
""",
        encoding="utf-8",
    )
    tools = PheasantTools(load_config(config_path))
    tools.sync_source("deferred-enrich", "corpus", "full")
    return tools


def test_a_deferred_memory_write_skips_the_whole_graph_walk(tmp_path: Path) -> None:
    tools = _deferred_enrichment_tools(tmp_path)
    try:
        dirty_scope = tools.engine._ENRICH_DIRTY_SCOPE.format(name="agent-memory")
        assert tools.engine.state.get_fingerprint(dirty_scope) is None

        tools.memory_write(
            "deferred-enrich",
            "See the runbook for how the Kestrel Gateway is operated.",
            scope="org",
        )

        assert _about_edge_count(tools) == 0, "a deferred write ran the whole-graph walk"
        assert tools.engine.state.get_fingerprint(dirty_scope) is not None
    finally:
        tools.engine.close()


def test_the_next_beat_enriches_once_and_a_second_beat_does_nothing(tmp_path: Path) -> None:
    tools = _deferred_enrichment_tools(tmp_path)
    try:
        dirty_scope = tools.engine._ENRICH_DIRTY_SCOPE.format(name="agent-memory")
        tools.memory_write(
            "deferred-enrich",
            "See the runbook for how the Kestrel Gateway is operated.",
            scope="org",
        )
        assert _about_edge_count(tools) == 0

        tools.sync_source("deferred-enrich", "agent-memory", "incremental")
        assert tools.engine.state.get_fingerprint(dirty_scope) is None
        first_pass_edges = _about_edge_count(tools)
        assert first_pass_edges > 0, "the deferred enrichment never ran"

        calls = {"similarity": 0, "cross_source": 0, "bridge": 0}
        builder = tools.engine.graph_builder
        original_similarity = builder.add_similarity_edges
        original_cross_source = builder.add_cross_source_edges
        original_bridge = tools.engine._bridge_memory

        def spy_similarity(*args, **kwargs):
            calls["similarity"] += 1
            return original_similarity(*args, **kwargs)

        def spy_cross_source(*args, **kwargs):
            calls["cross_source"] += 1
            return original_cross_source(*args, **kwargs)

        def spy_bridge(*args, **kwargs):
            calls["bridge"] += 1
            return original_bridge(*args, **kwargs)

        builder.add_similarity_edges = spy_similarity
        builder.add_cross_source_edges = spy_cross_source
        tools.engine._bridge_memory = spy_bridge
        try:
            tools.sync_source("deferred-enrich", "agent-memory", "incremental")
        finally:
            builder.add_similarity_edges = original_similarity
            builder.add_cross_source_edges = original_cross_source
            tools.engine._bridge_memory = original_bridge

        assert calls == {"similarity": 0, "cross_source": 0, "bridge": 0}, calls
        assert _about_edge_count(tools) == first_pass_edges
    finally:
        tools.engine.close()


def test_a_no_op_memory_write_never_marks_the_source_dirty(tmp_path: Path) -> None:
    tools = _deferred_enrichment_tools(tmp_path)
    try:
        dirty_scope = tools.engine._ENRICH_DIRTY_SCOPE.format(name="agent-memory")
        tools.memory_write("deferred-enrich", "A note nobody references.", scope="org")
        tools.sync_source("deferred-enrich", "agent-memory", "incremental")
        assert tools.engine.state.get_fingerprint(dirty_scope) is None

        result = tools.memory_write("deferred-enrich", "A note nobody references.", scope="org")
        assert not result["created"]
        assert tools.engine.state.get_fingerprint(dirty_scope) is None
    finally:
        tools.engine.close()


def test_observing_a_call_never_touches_the_index(tmp_path: Path) -> None:
    from pheasant.sync.log_queue import hot_row_count, write_events
    from pheasant.telemetry.interactions import InteractionEvent

    tools = _deferred_enrichment_tools(tmp_path)
    try:
        engine = tools.engine
        dirty_scope = engine._ENRICH_DIRTY_SCOPE.format(name="agent-memory")
        tools.sync_source("deferred-enrich", "agent-memory", "incremental")

        def counts() -> tuple[int, int, int]:
            return (
                engine.state.rows("SELECT COUNT(*) AS c FROM artifacts", ())[0]["c"],
                engine.state.rows("SELECT COUNT(*) AS c FROM chunks", ())[0]["c"],
                engine.state.rows("SELECT COUNT(*) AS c FROM memory_records", ())[0]["c"],
            )

        before = counts()
        write_events(
            engine.state,
            [
                InteractionEvent(
                    kb_id="deferred-enrich",
                    operation="search_context",
                    trace_id=f"{index:032x}",
                    span_id=f"{index:016x}",
                    started_at="2026-01-01T00:00:00.000000Z",
                    query_text="where is the watcher",
                )
                for index in range(25)
            ],
        )

        assert hot_row_count(engine.state) == 25
        assert counts() == before
        assert engine.state.get_fingerprint(dirty_scope) is None

        result = tools.sync_source("deferred-enrich", "agent-memory", "incremental")
        assert result["indexed_artifacts"] == 0
        assert counts() == before
    finally:
        tools.engine.close()


def test_a_sync_is_unchanged_when_observation_is_off(sync_engine: object) -> None:
    first = sync_result_counts(run_sync(sync_engine, mode="full"), sync_engine)
    second = sync_result_counts(run_sync(sync_engine, mode="full"), sync_engine)

    assert second == first
    assert all(value > 0 for value in second.values())
    assert sync_engine.state.rows("SELECT COUNT(*) AS c FROM interaction_events", ())[0]["c"] == 0
    assert sync_engine.state.rows("SELECT COUNT(*) AS c FROM log_tasks", ())[0]["c"] == 0


def test_a_web_collection_resync_is_free_and_state_is_unchanged(tmp_path: Path) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from pheasant.config.schema import PheasantConfig

    page = b"<html><body><p>idempotent web page body</p></body></html>"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        config = PheasantConfig.model_validate(
            {
                "pheasant": {
                    "name": "web-idempotency",
                    "state_path": str(tmp_path / "state"),
                    "workspace_root": str(tmp_path),
                    "exports_path": str(tmp_path / "exports"),
                },
                "ingestion": {"extractor": {"html_text": True}},
                "sources": [
                    {
                        "name": "web",
                        "type": "web_collection",
                        "urls": [f"{base}/post", f"{base}/about.html"],
                        "connector": {"allow_experimental": True},
                        "sync": {"on_startup": False},
                    }
                ],
            }
        )
        engine = SyncEngine(config)
        first = engine.sync_source("web", "incremental")
        snapshot = engine.state.rows(
            "SELECT id, sha256 FROM artifacts WHERE source_id = ? ORDER BY id", ("web",)
        )
        second = engine.sync_source("web", "incremental")
        after = engine.state.rows(
            "SELECT id, sha256 FROM artifacts WHERE source_id = ? ORDER BY id", ("web",)
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert first.indexed_artifacts == 2
    assert second.indexed_artifacts == 0
    assert second.skipped_artifacts == 2
    assert [dict(r) for r in snapshot] == [dict(r) for r in after]


def test_an_exa_webset_resync_is_free_and_state_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.config.schema import PheasantConfig
    from pheasant.web import exa
    from tests.fake_exa import FakeExa

    fake = FakeExa()
    monkeypatch.setattr(exa, "DEFAULT_TRANSPORT", fake)
    monkeypatch.setenv("EXA_IDEMPOTENCY_KEY", "exa-idempotency-key")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "webset-idempotency",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path),
                "exports_path": str(tmp_path / "exports"),
            },
            "sources": [
                {
                    "name": "webset",
                    "type": "exa_webset",
                    "path": "/unused",
                    "include": ["**/*"],
                    "connector": {"api_key_env": "EXA_IDEMPOTENCY_KEY", "connection": "none"},
                    "exa_webset": {"webset_id": "ws_abc"},
                    "sync": {"on_startup": False},
                }
            ],
        }
    )
    engine = SyncEngine(config)
    first = engine.sync_source("webset", "incremental")
    snapshot = engine.state.rows(
        "SELECT id, sha256 FROM artifacts WHERE source_id = ? ORDER BY id", ("webset",)
    )
    second = engine.sync_source("webset", "incremental")
    after = engine.state.rows(
        "SELECT id, sha256 FROM artifacts WHERE source_id = ? ORDER BY id", ("webset",)
    )

    assert first.indexed_artifacts == 9
    assert second.indexed_artifacts == 0
    assert [dict(r) for r in snapshot] == [dict(r) for r in after]


def test_web_crawl_resumes_discovery_without_reindexing_old_pages(tmp_path, monkeypatch):
    from pheasant.config.schema import PheasantConfig
    from pheasant.sync import web_discovery

    root = "https://example.com"
    careers = "https://careers.example.com"
    replies = {
        root + "/robots.txt": (200, "text/plain", "User-agent: *\nDisallow: /private"),
        root + "/sitemap.xml": (
            200,
            "application/xml",
            "<urlset><url><loc>https://example.com/investors</loc></url></urlset>",
        ),
        root + "/": (
            200,
            "text/html",
            '<a href="https://careers.example.com/jobs?utm_source=home#top">Jobs</a>'
            '<a href="https://not-example.com/">Unrelated</a><a href="/private">Private</a>',
        ),
        root + "/investors": (200, "text/html", "<p>Quarterly financial reports.</p>"),
        careers + "/jobs": (200, "text/html", "<p>Current engineering positions.</p>"),
    }
    requested = []

    def get(address, headers, timeout):
        requested.append(address)
        status, mime, body = replies.get(address, (404, "text/plain", ""))
        return status, {"Content-Type": mime}, body.encode()

    monkeypatch.setattr(web_discovery, "_get", get)
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "crawl-idempotency",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path),
                "exports_path": str(tmp_path / "exports"),
            },
            "ingestion": {"extractor": {"html_text": True}},
            "sources": [
                {
                    "name": "web",
                    "type": "web_collection",
                    "urls": [root + "/"],
                    "connector": {"allow_experimental": True, "crawl": True},
                }
            ],
        }
    )
    engine = SyncEngine(config)
    assert engine.sync_source("web", "validate_only").status == "validated"
    assert requested == [root + "/robots.txt", root + "/"]
    requested.clear()
    assert engine.sync_source("web", "incremental").indexed_artifacts == 2
    assert engine.sync_source("web", "incremental").indexed_artifacts == 1
    assert engine.sync_source("web", "incremental").indexed_artifacts == 0
    assert requested.count(root + "/") == 1
    assert requested.count(careers + "/jobs") == 1
    assert root + "/private" not in requested
    assert all("not-example.com" not in address for address in requested)
    assert engine.sync_source("web", "full").indexed_artifacts == 3


def test_a_document_embedding_an_image_resyncs_to_the_same_state(tmp_path: Path) -> None:
    from pheasant.config.schema import PheasantConfig
    from pheasant.ingestion.media import media_store_for_config
    from pheasant.sync.engine import SyncEngine

    fixture = Path(__file__).parent / "fixtures" / "sample_workspace" / "images" / "diagram.png"
    workspace = tmp_path / "workspace"
    (workspace / "img").mkdir(parents=True)
    (workspace / "img" / "arch.png").write_bytes(fixture.read_bytes())
    (workspace / "design.md").write_text("# Design\n\n![Arch](img/arch.png)\n", encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "embeds-idempotency",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "sources": [
                {
                    "name": "docs",
                    "type": "document_folder",
                    "path": str(workspace),
                    "include": ["**/*.md", "**/*.png"],
                }
            ],
        }
    )
    engine = SyncEngine(config)
    store = media_store_for_config(config)

    def embeds() -> int:
        graph = engine.graph_builder.graph
        return sum(
            1
            for _s, _t, edges in graph.out_edges("file:docs:design.md:branch=none")
            for data in edges.values()
            if data.get("type") == "embeds"
        )

    def stored() -> dict[str, int]:
        return {str(p): p.stat().st_mtime_ns for p in store.root.rglob("*.png")}

    engine.sync_source("docs", "full")
    first = (embeds(), stored(), engine.loaded_graph_generation)
    assert first[0] == 2, "one edge to the link stub, one to the resolved image"
    assert len(first[1]) == 1

    incremental = engine.sync_source("docs", "incremental")
    assert incremental.indexed_artifacts == 0
    assert (embeds(), stored(), engine.loaded_graph_generation) == first

    engine.sync_source("docs", "full")
    assert embeds() == first[0], "a full re-sync must not duplicate the resolved edge"
    assert stored() == first[1], "unchanged bytes are never rewritten"
    engine.close()


def test_an_edit_that_drops_an_image_link_drops_the_figure(tmp_path: Path) -> None:
    from pheasant.config.schema import PheasantConfig
    from pheasant.graph.figures import collect_figures
    from pheasant.sync.engine import SyncEngine

    fixture = Path(__file__).parent / "fixtures" / "sample_workspace" / "images" / "diagram.png"
    workspace = tmp_path / "workspace"
    (workspace / "img").mkdir(parents=True)
    (workspace / "img" / "old.png").write_bytes(fixture.read_bytes())
    (workspace / "img" / "new.png").write_bytes(fixture.read_bytes() + b"\x02")
    page = workspace / "design.md"
    page.write_text("# Design\n\n![Old](img/old.png)\n", encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "embeds-edits",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "sources": [
                {
                    "name": "docs",
                    "type": "document_folder",
                    "path": str(workspace),
                    "include": ["**/*.md", "**/*.png"],
                }
            ],
        }
    )
    engine = SyncEngine(config)
    doc = "file:docs:design.md:branch=none"

    def shown() -> list[str]:
        figures = collect_figures(engine.graph_builder.graph, [doc])
        return [figure["relative_path"] for figure in figures]

    engine.sync_source("docs", "full")
    assert shown() == ["img/old.png"]

    engine.sync_source("docs", "incremental")
    assert shown() == ["img/old.png"], "an unchanged page keeps its figure"

    page.write_text("# Design\n\n![New](img/new.png)\n", encoding="utf-8")
    engine.sync_source("docs", "incremental")
    assert shown() == ["img/new.png"], "a re-pointed link moves the figure"

    page.write_text("# Design\n\nThe diagram was removed.\n", encoding="utf-8")
    engine.sync_source("docs", "incremental")
    assert shown() == [], "a removed link removes the figure"

    engine.reload_graph()
    assert collect_figures(engine.serving_graph(), [doc]) == []
    engine.close()


def test_editing_a_file_incrementally_retracts_its_old_chunk_nodes(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    page = workspace / "notes.md"
    page.write_text("# Notes\n\nversion zero\n", encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "chunk-leak",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "sources": [
                {
                    "name": "docs",
                    "type": "document_folder",
                    "path": str(workspace),
                    "include": ["**/*.md"],
                }
            ],
        }
    )
    engine = SyncEngine(config)

    def chunk_nodes(graph) -> list[str]:
        return sorted(
            node_id for node_id, attrs in graph.iter_nodes() if attrs.get("type") == "chunk"
        )

    engine.sync_source("docs", "full")
    baseline = len(chunk_nodes(engine.graph_builder.graph))
    assert baseline >= 1

    for edit in range(1, 4):
        page.write_text(f"# Notes\n\nversion {edit}\n", encoding="utf-8")
        engine.sync_source("docs", "incremental")
        assert len(chunk_nodes(engine.graph_builder.graph)) == baseline

    before = engine.loaded_graph_generation
    engine.sync_source("docs", "incremental")
    assert engine.loaded_graph_generation == before

    engine.reload_graph()
    assert len(chunk_nodes(engine.serving_graph())) == baseline
    engine.close()


def test_auto_chunking_resyncs_to_the_same_state_and_switching_reindexes_once(
    tmp_path: Path,
) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "tariff.txt").write_text(
        "ARTICLE I DEFINITIONS\n\n"
        + "".join(
            f"1.{n} Defined Term {n}\n\nThe term {n} means the obligations of the provider.\n\n"
            for n in range(1, 10)
        )
        + "ARTICLE II SERVICE\n\n2.1 Network Service\n\n"
        + "Service shall be provided pursuant to this section. " * 120,
        encoding="utf-8",
    )
    (corpus / "notes.md").write_text("# Notes\n\n## One\n\nalpha\n\n## Two\n\nbeta\n", "utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "auto-chunking",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "sources": [
                {
                    "name": "docs",
                    "type": "document_folder",
                    "path": str(corpus),
                    "include": ["**/*.txt", "**/*.md"],
                }
            ],
        }
    )
    engine = SyncEngine(config)
    try:
        assert engine.sync_source("docs", "full").indexed_artifacts == 2
        config.sources[0].chunking.strategy = "fixed"
        assert engine.sync_source("docs", "incremental").indexed_artifacts == 0

        config.sync.source_processing.chunk_strategy = "auto"
        assert engine.sync_source("docs", "incremental").indexed_artifacts == 2
        before = engine.loaded_graph_generation
        chunks_before = engine.state.rows(
            "SELECT id, text, heading_path FROM chunks ORDER BY id", ()
        )
        assert engine.sync_source("docs", "incremental").indexed_artifacts == 0
        assert engine.loaded_graph_generation == before

        graph = engine.graph_builder.graph
        artifact = dict(graph.nodes["file:docs:tariff.txt:branch=none"])
        assert artifact["chunk_plan"]["profile"] == "structured"
        headings = [n for n, attrs in graph.iter_nodes() if attrs.get("type") == "heading"]
        assert headings, "auto should emit the outline it chunked by"

        engine.sync_source("docs", "full")
        assert (
            engine.state.rows("SELECT id, text, heading_path FROM chunks ORDER BY id", ())
            == chunks_before
        )
    finally:
        engine.close()


def test_okf_bundle_graph_is_stable_across_resync_and_restart(tmp_path: Path) -> None:
    from tests.test_okf_bundles import write_bundle

    corpus = write_bundle(tmp_path / "bundle")
    payload = {
        "pheasant": {
            "name": "okf-idempotency",
            "state_path": str(tmp_path / "state"),
            "workspace_root": str(tmp_path),
            "exports_path": str(tmp_path / "exports"),
        },
        "storage": {"graph_snapshots": False},
        "sources": [{"name": "kb", "type": "document_folder", "path": str(corpus)}],
    }

    def okf_edges(graph) -> set[tuple[str, str, str]]:
        return {
            (source, target, data["type"])
            for (source, target), edge_map in graph.iter_edges()
            for data in edge_map.values()
            if data.get("enrichment_pass") == "okf"
        }

    first = SyncEngine(PheasantConfig.model_validate(payload))
    try:
        first.sync_source("kb", "full")
        edges = okf_edges(first.graph_builder.graph)
        generation = first.loaded_graph_generation
        assert edges and "okf_bundle:kb:." in first.graph_builder.graph
        assert first.sync_source("kb", "incremental").indexed_artifacts == 0
        assert okf_edges(first.graph_builder.graph) == edges
        assert first.loaded_graph_generation == generation
    finally:
        first.close()

    reopened = SyncEngine(PheasantConfig.model_validate(payload))
    try:
        assert okf_edges(reopened.serving_graph()) == edges
        readme = corpus / "README.md"
        readme.write_text(readme.read_text(encoding="utf-8") + "\nMore.\n", encoding="utf-8")
        assert reopened.sync_source("kb", "incremental").indexed_artifacts == 1
        assert okf_edges(reopened.graph_builder.graph) == edges
    finally:
        reopened.close()


def test_a_full_resync_does_not_leave_a_dropped_edge_in_the_rows(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.md").write_text("# A\n\nSee [b](b.md).\n", encoding="utf-8")
    (workspace / "b.md").write_text("# B\n\nTarget.\n", encoding="utf-8")
    payload = {
        "pheasant": {
            "name": "resync-cascade",
            "state_path": str(tmp_path / "state"),
            "workspace_root": str(tmp_path),
            "exports_path": str(tmp_path / "exports"),
        },
        "storage": {"graph_snapshots": False},
        "sources": [{"name": "docs", "type": "markdown_folder", "path": str(workspace)}],
    }
    a, b = "file:docs:a.md:branch=none", "file:docs:b.md:branch=none"

    def link(graph) -> list[str]:
        return [data["type"] for data in (graph.get_edge_data(a, b) or {}).values()]

    engine = SyncEngine(PheasantConfig.model_validate(payload))
    try:
        engine.sync_source("docs", "full")
        assert link(engine.graph_builder.graph) == ["references"]
        (workspace / "a.md").write_text("# A\n\nNo link any more.\n", encoding="utf-8")
        engine.sync_source("docs", "full")
        assert link(engine.graph_builder.graph) == []
        rows = engine.graph_store.rows
        maintained = engine.state.rows(
            "SELECT nodes, edges, node_fold, edge_fold FROM graph_generations WHERE kb_id=?",
            ("resync-cascade",),
        )[0]
        recomputed = rows.recompute_folds("resync-cascade")
        assert str(maintained["edge_fold"]) == recomputed["edge_fold"]
        assert str(maintained["node_fold"]) == recomputed["node_fold"]
        assert (int(maintained["nodes"]), int(maintained["edges"])) == rows.recount(
            "resync-cascade"
        )
    finally:
        engine.close()

    reopened = SyncEngine(PheasantConfig.model_validate(payload))
    try:
        assert link(reopened.graph_builder.graph) == []
        assert link(reopened.serving_graph()) == []
    finally:
        reopened.close()


def test_a_polyglot_repository_resyncs_to_the_same_graph(tmp_path: Path) -> None:
    import shutil

    workspace = tmp_path / "ws"
    shutil.copytree(Path(__file__).parent / "fixtures" / "polyglot", workspace)
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "polyglot-idempotency",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "sources": [{"name": "poly", "type": "document_folder", "path": str(workspace)}],
        }
    )
    engine = SyncEngine(config)

    def shape() -> tuple[set[str], set[tuple[str, str, str]]]:
        graph = engine.graph_builder.graph
        link = graph.to_node_link()
        return (
            {node["id"] for node in link["nodes"]},
            {(edge["source"], edge["target"], edge.get("type")) for edge in link["links"]},
        )

    try:
        assert engine.sync_source("poly", "full").indexed_artifacts > 40
        first = shape()
        generation = engine.loaded_graph_generation
        assert engine.sync_source("poly", "incremental").indexed_artifacts == 0
        assert shape() == first
        assert engine.loaded_graph_generation == generation
        engine.sync_source("poly", "full")
        assert shape() == first
    finally:
        engine.close()


def _edit_corpus(root: Path, *, edited: bool) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "store.py").write_text("x = 1\n")
    (root / "util.py").write_text("y = 1\n")
    (root / "store.ts").write_text("export const a = 1;\n")
    (root / "util.ts").write_text("export const b = 1;\n")
    (root / "lib.ts").write_text('import { a } from "./store";\nfunction keep() { shared(); }\n')
    (root / "internal" / "db").mkdir(parents=True, exist_ok=True)
    (root / "internal" / "db" / "db.go").write_text("package db\n\nfunc Open() {}\n")
    if not edited:
        (root / "main.py").write_text("import store\nimport util\n\ndef run():\n    gone()\n")
        (root / "app.ts").write_text(
            'import { a } from "./store";\nimport { b } from "./util";\n'
            "function run() { gone(); shared(); }\n"
        )
        (root / "cmd.go").write_text(
            'package main\n\nimport "acme.io/app/internal/db"\n\nfunc run() { db.Open() }\n'
        )
    else:
        (root / "main.py").write_text("import store\n\n\ndef start():\n    other()\n")
        (root / "app.ts").write_text(
            'import { a } from "./store";\n\n\nfunction start() { other(); shared(); }\n'
        )
        (root / "cmd.go").write_text("package main\n\nfunc start() { other() }\n")


def _graph_engine(tmp_path: Path, name: str, workspace: Path) -> SyncEngine:
    return SyncEngine(
        PheasantConfig.model_validate(
            {
                "pheasant": {
                    "name": "edit-retraction",
                    "state_path": str(tmp_path / name / "state"),
                    "workspace_root": str(workspace),
                    "exports_path": str(tmp_path / name / "exports"),
                },
                "storage": {"graph_snapshots": False},
                "sources": [{"name": "code", "type": "document_folder", "path": str(workspace)}],
            }
        )
    )


def _graph_shape(engine: SyncEngine) -> tuple[set[str], set[tuple[str, str, str]]]:
    link = engine.graph_builder.graph.to_node_link()
    return (
        {node["id"] for node in link["nodes"]},
        {(edge["source"], edge["target"], edge.get("type")) for edge in link["links"]},
    )


def test_an_edit_leaves_exactly_the_graph_a_full_sync_of_the_new_text_draws(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"
    _edit_corpus(workspace, edited=False)
    engine = _graph_engine(tmp_path, "incremental", workspace)
    try:
        engine.sync_source("code", "full")
        _edit_corpus(workspace, edited=True)
        assert engine.sync_source("code", "incremental").indexed_artifacts == 3
        incremental = _graph_shape(engine)
    finally:
        engine.close()

    reference = _graph_engine(tmp_path, "full", workspace)
    try:
        reference.sync_source("code", "full")
        assert incremental == _graph_shape(reference)
    finally:
        reference.close()

    nodes, edges = incremental
    labels = " ".join(nodes)
    assert "util" not in {edge[1].rsplit(":", 1)[-1] for edge in edges if edge[2] == "imports"}
    assert ":run-" not in labels and "gone" not in labels
    assert any("shared" in node for node in nodes)


def test_an_edit_keeps_what_another_file_still_points_at(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    _edit_corpus(workspace, edited=False)
    engine = _graph_engine(tmp_path, "one", workspace)
    try:
        engine.sync_source("code", "full")
        (workspace / "app.ts").write_text("function start() { other(); }\n")
        engine.sync_source("code", "incremental")
        graph = engine.graph_builder.graph
        attrs = dict(graph.iter_nodes())
        stub = next(
            node_id
            for node_id, a in attrs.items()
            if a.get("type") == "external_reference" and a.get("reference") == "./store"
        )
        callers = {source for (source, target), _ in graph.iter_edges() if target == stub}
        assert {attrs[c].get("relative_path") for c in callers} == {"lib.ts"}
        assert any(
            a.get("symbol_type") == "call_target" and a.get("name") == "shared"
            for a in attrs.values()
        )
    finally:
        engine.close()


def _state_shape(engine: SyncEngine) -> dict[str, list]:
    def column(sql: str) -> list:
        return sorted(str(row[0]) for row in engine.state.rows(sql))

    return {
        "artifacts": column("SELECT relative_path FROM artifacts"),
        "chunks": column("SELECT id FROM chunks"),
        "fts": column("SELECT artifact_id FROM chunks_fts"),
        "symbols": column("SELECT id FROM symbols"),
        "terms": column("SELECT node_id FROM artifact_terms"),
    }


def _text_hits(engine: SyncEngine, query: str) -> list[str]:
    search = HybridSearch(SearchStore(engine.state), vector=None)
    hits = search.search_context(
        engine.config.knowledge_base_id, query, mode="text", max_results=10
    )["results"]
    return sorted({hit.get("relative_path") for hit in hits})


def _deletion_corpus(root: Path) -> None:
    (root / "pkg").mkdir(parents=True, exist_ok=True)
    (root / "store.ts").write_text("export const a = 1;\n")
    (root / "keep.ts").write_text('import { a } from "./store";\nfunction keep() { shared(); }\n')
    (root / "gone.ts").write_text(
        'import { a } from "./store";\nfunction only() { shared(); onlyHere(); }\n'
    )
    (root / "pkg" / "lib.py").write_text("import store\n\ndef helper():\n    pass\n")
    (root / "notes.md").write_text("# Notes\n\nThe zebra crossing is on Elm street.\n")
    with zipfile.ZipFile(root / "bundle.zip", "w") as archive:
        archive.writestr("a.md", "# A\n\nalpha member\n")
        archive.writestr("b.md", "# B\n\nbravo member\n")


def _delete_from(root: Path) -> None:
    (root / "gone.ts").unlink()
    (root / "notes.md").unlink()
    (root / "pkg" / "lib.py").unlink()
    (root / "pkg").rmdir()
    with zipfile.ZipFile(root / "bundle.zip", "w") as archive:
        archive.writestr("a.md", "# A\n\nalpha member\n")


def _deletion_engine(tmp_path: Path, name: str, workspace: Path) -> SyncEngine:
    return SyncEngine(
        PheasantConfig.model_validate(
            {
                "pheasant": {
                    "name": "deletion",
                    "state_path": str(tmp_path / name / "state"),
                    "workspace_root": str(workspace),
                    "exports_path": str(tmp_path / name / "exports"),
                },
                "storage": {"graph_snapshots": False},
                "sources": [
                    {
                        "name": "docs",
                        "type": "document_folder",
                        "path": str(workspace),
                        "include": [*DEFAULT_INCLUDES, "**/*.zip"],
                    }
                ],
            }
        )
    )


def test_a_deleted_file_leaves_exactly_what_a_full_sync_of_the_remaining_tree_holds(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"
    _deletion_corpus(workspace)
    engine = _deletion_engine(tmp_path, "incremental", workspace)
    try:
        engine.sync_source("docs", "full")
        _delete_from(workspace)
        result = engine.sync_source("docs", "incremental")
        assert result.details.get("removed_artifacts") == 4
        incremental = (_state_shape(engine), _graph_shape(engine))
        assert _text_hits(engine, "zebra") == []
        generation = engine.loaded_graph_generation
        again = engine.sync_source("docs", "incremental")
        assert "removed_artifacts" not in again.details
        assert engine.loaded_graph_generation == generation
    finally:
        engine.close()

    reference = _deletion_engine(tmp_path, "full", workspace)
    try:
        reference.sync_source("docs", "full")
        assert incremental == (_state_shape(reference), _graph_shape(reference))
    finally:
        reference.close()

    nodes, _ = incremental[1]
    assert not any(":pkg" in node for node in nodes)
    assert not any("onlyhere" in node for node in nodes)
    assert any("call:typescript:shared" in node for node in nodes)


def test_archiving_files_equals_a_full_sync_without_them_and_reinstating_undoes_it(
    tmp_path: Path,
) -> None:
    from pheasant.services import ServiceContext, archive

    workspace = tmp_path / "ws"
    _deletion_corpus(workspace)
    pristine = _deletion_engine(tmp_path, "pristine", workspace)
    try:
        pristine.sync_source("docs", "full")
        original = (_state_shape(pristine), _graph_shape(pristine))
        member = next(
            str(row["relative_path"])
            for row in pristine.state.rows("SELECT relative_path FROM artifacts")
            if str(row["relative_path"]).endswith("b.md")
        )
    finally:
        pristine.close()

    engine = _deletion_engine(tmp_path, "archived", workspace)
    try:
        engine.sync_source("docs", "full")
        context = ServiceContext(
            config=engine.config, state=engine.state, searcher=None, engine=engine
        )
        names = ["gone.ts", "notes.md", "pkg/lib.py", member]
        assert (
            archive.archive_documents(context, archive.ArchiveRequest(documents=names))["status"]
            == "removed"
        )
        archived = (_state_shape(engine), _graph_shape(engine))
        generation = engine.loaded_graph_generation
        assert engine.sync_source("docs", "incremental").indexed_artifacts == 0
        assert engine.loaded_graph_generation == generation
        engine.sync_source("docs", "full")
        assert (_state_shape(engine), _graph_shape(engine)) == archived

        archive.reinstate_documents(context, archive.ArchiveRequest(documents=names))
        assert (_state_shape(engine), _graph_shape(engine)) == original
    finally:
        engine.close()

    deleted = tmp_path / "deleted"
    _deletion_corpus(deleted)
    _delete_from(deleted)
    reference = _deletion_engine(tmp_path, "reference", deleted)
    try:
        reference.sync_source("docs", "full")
        assert archived == (_state_shape(reference), _graph_shape(reference))
    finally:
        reference.close()


def test_a_file_deleted_and_restored_is_indexed_again(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    _deletion_corpus(workspace)
    engine = _deletion_engine(tmp_path, "restore", workspace)
    try:
        engine.sync_source("docs", "full")
        body = (workspace / "notes.md").read_text()
        (workspace / "notes.md").unlink()
        engine.sync_source("docs", "incremental")
        (workspace / "notes.md").write_text(body)
        assert engine.sync_source("docs", "incremental").indexed_artifacts == 1
        assert _text_hits(engine, "zebra") == ["notes.md"]
    finally:
        engine.close()


def test_a_deleted_file_loses_its_vectors(tmp_path: Path) -> None:
    engine = make_vector_engine(tmp_path)
    try:
        engine.sync_source("notes", "full")
        before = engine.vectors.store.count()
        (tmp_path / "vector-workspace" / "notes" / "kitchen.md").unlink()
        engine.sync_source("notes", "incremental")
        live = {str(row["id"]) for row in engine.state.rows("SELECT id FROM chunks")}
        assert engine.vectors.store.count() == len(live) < before
    finally:
        engine.close()


def test_an_empty_listing_removes_nothing(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    _deletion_corpus(workspace)
    engine = _deletion_engine(tmp_path, "empty", workspace)
    try:
        engine.sync_source("docs", "full")
        before = _state_shape(engine)
        for path in sorted(workspace.rglob("*"), reverse=True):
            path.rmdir() if path.is_dir() else path.unlink()
        result = engine.sync_source("docs", "incremental")
        assert "removed_artifacts" not in result.details
        assert _state_shape(engine) == before
    finally:
        engine.close()


def test_a_connector_that_lists_only_changes_never_prunes(tmp_path: Path) -> None:
    from pheasant.sync import connector_registry
    from pheasant.sync.connectors import ConnectorItem, ConnectorPayload, SourceConnector

    pages = {"one.md": b"# One\n\nfirst page\n", "two.md": b"# Two\n\nsecond page\n"}
    listed: list[str] = list(pages)

    class ChangesOnly(SourceConnector):
        connector_type = "changes_only"

        def list_items(self):
            return [ConnectorItem(f"c:{p}", p, f"c://{p}", "text/markdown") for p in listed]

        def read_item(self, item):
            return ConnectorPayload(item=item, content=pages[item.relative_path])

    connector_registry.register_connector_class("changes_only", ChangesOnly)
    engine = SyncEngine(
        PheasantConfig.model_validate(
            {
                "pheasant": {
                    "name": "changes-only",
                    "state_path": str(tmp_path / "state"),
                    "workspace_root": str(tmp_path),
                    "exports_path": str(tmp_path / "exports"),
                },
                "sources": [{"name": "feed", "type": "changes_only", "include": []}],
            }
        )
    )
    try:
        engine.sync_source("feed", "full")
        listed[:] = ["two.md"]
        result = engine.sync_source("feed", "incremental")
        assert "removed_artifacts" not in result.details
        rows = engine.state.rows("SELECT relative_path FROM artifacts ORDER BY relative_path")
        assert [row["relative_path"] for row in rows] == ["one.md", "two.md"]
    finally:
        engine.close()
        connector_registry.reset_connector_registry()


def test_two_names_one_symbol_id_index_both_and_resync_unchanged(tmp_path: Path) -> None:
    code = tmp_path / "workspace" / "lib"
    code.mkdir(parents=True)
    (code / "wintypes.py").write_text(
        "import ctypes\n\n_LARGE_INTEGER = LARGE_INTEGER = ctypes.c_longlong\n\n"
        "def lookup(name):\n    return name\n\nlookup = lookup\n"
    )
    (code / "other.py").write_text("def after():\n    return 1\n")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "symbols",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path / "workspace"),
                "exports_path": str(tmp_path / "exports"),
            },
            "sources": [{"name": "lib", "type": "repository", "path": str(code)}],
        }
    )
    engine = SyncEngine(config)
    try:
        engine.sync_source("lib", "full")

        def symbols() -> dict[str, str]:
            return {
                str(row["id"]): str(row["name"])
                for row in engine.state.rows("SELECT id, name FROM symbols")
            }

        first = symbols()
        names = sorted(first.values())
        assert names.count("_LARGE_INTEGER") == 1 and names.count("LARGE_INTEGER") == 1
        assert "after" in names, "the file after the collision was not indexed"
        assert "symbol:symbols:lib:wintypes.py:large_integer-3" in first
        assert len(first) == len(set(first))
        assert engine.sync_source("lib", "incremental").indexed_artifacts == 0
        engine.sync_source("lib", "full")
        assert symbols() == first
        graph = engine.graph_store.load(engine.config.knowledge_base_id)
        assert set(first) <= {node_id for node_id, _attrs in graph.iter_nodes()}
    finally:
        engine.close()


class _FlakySite:
    def __init__(self) -> None:
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        site = self
        self.broken: set[str] = set()
        self.codes: dict[str, int] = {}

        class Pages(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - http.server's spelling
                name = self.path.strip("/")
                if name in site.broken:
                    self.send_response(site.codes.get(name, 500))
                    self.end_headers()
                    return
                body = f"Page {name} mentions marker{name} once.".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Pages)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def flaky_site():
    site = _FlakySite()
    try:
        yield site
    finally:
        site.close()


def _web_engine(root: Path, base: str, pages: list[str]) -> SyncEngine:
    return SyncEngine(
        PheasantConfig.model_validate(
            {
                "pheasant": {
                    "name": "flaky",
                    "state_path": str(root / "state"),
                    "workspace_root": str(root),
                    "exports_path": str(root / "exports"),
                },
                "sources": [
                    {
                        "name": "site",
                        "type": "web_collection",
                        "path": "/unused",
                        "urls": [f"{base}/{page}" for page in pages],
                        "connector": {"allow_experimental": True},
                        "sync": {"interval_seconds": 0},
                    }
                ],
            }
        )
    )


def _site_state(engine: SyncEngine) -> dict[str, list]:
    return {
        "artifacts": sorted(
            (str(r["relative_path"]), str(r["sha256"]))
            for r in engine.state.rows("SELECT relative_path, sha256 FROM artifacts")
        ),
        "chunks": sorted(str(r["id"]) for r in engine.state.rows("SELECT id FROM chunks")),
    }


def test_an_unreadable_page_is_recorded_and_the_rest_of_the_sync_goes_on(
    tmp_path: Path, flaky_site: _FlakySite
) -> None:
    from pheasant.services import ServiceContext
    from pheasant.services.inventory_detail import source as describe_source

    pages = ["one", "two", "three"]
    engine = _web_engine(tmp_path / "flaky", flaky_site.base, pages)
    try:
        flaky_site.broken = {"two"}
        result = engine.sync_source("site", "incremental")
        assert result.status == "healthy"
        assert result.details["readable_percent"] == 66.6
        assert result.indexed_artifacts == 2
        assert result.details["unreadable_items"] == 1
        assert result.details["unreadable"][0]["path"].endswith("two.txt")
        assert "HTTPError" in result.details["unreadable"][0]["error"]
        context = ServiceContext(config=engine.config, state=engine.state, searcher=None)
        described = describe_source(context, "site")
        assert described["source"]["status"] == "healthy"
        assert described["source"]["health"]["percent"] == 66.6
        assert described["last_sync"]["status"] == "healthy"
        assert described["last_sync"]["unreadable_items"] == 1
        assert described["last_sync"]["unreadable"][0]["path"].endswith("two.txt")

        flaky_site.broken = {"one"}
        engine.sync_source("site", "incremental")
        assert engine.state.rows(
            "SELECT 1 FROM artifacts WHERE relative_path LIKE ?", ("%one.txt",)
        ), "a page that failed to fetch was dropped from the index"

        flaky_site.broken = set()
        assert engine.sync_source("site", "incremental").status == "healthy"
        assert describe_source(context, "site")["last_sync"]["unreadable_items"] == 0
        recovered = _site_state(engine)
    finally:
        engine.close()

    fresh = _web_engine(tmp_path / "fresh", flaky_site.base, pages)
    try:
        fresh.sync_source("site", "full")
        assert recovered == _site_state(fresh)
    finally:
        fresh.close()


def test_a_sync_that_can_read_nothing_still_fails(tmp_path: Path, flaky_site: _FlakySite) -> None:
    engine = _web_engine(tmp_path, flaky_site.base, ["one", "two"])
    try:
        flaky_site.broken = {"one", "two"}
        with pytest.raises(RuntimeError, match="could not read any of the 2 item"):
            engine.sync_source("site", "incremental")
    finally:
        engine.close()


def test_a_source_whose_only_page_is_permanently_refused_ends_degraded(
    tmp_path: Path, flaky_site: _FlakySite
) -> None:
    from pheasant.services import ServiceContext
    from pheasant.services.inventory_detail import source as describe_source

    engine = _web_engine(tmp_path, flaky_site.base, ["only"])
    try:
        flaky_site.broken = {"only"}
        flaky_site.codes = {"only": 403}
        result = engine.sync_source("site", "incremental")
        assert result.status == "degraded"
        assert result.details["unreadable_items"] == 1
        assert result.details["unreadable"][0]["path"].endswith("only.txt")
        assert "403" in result.details["unreadable"][0]["error"]
        context = ServiceContext(config=engine.config, state=engine.state, searcher=None)
        described = describe_source(context, "site")
        assert described["last_sync"]["status"] == "degraded"
        assert described["last_sync"]["unreadable_items"] == 1
        before = _site_state(engine)

        again = engine.sync_source("site", "incremental")
        assert again.status == "degraded"
        assert _site_state(engine) == before
    finally:
        engine.close()


def test_a_refused_page_is_an_unreadable_item_on_the_remote_path_too(
    tmp_path: Path, flaky_site: _FlakySite
) -> None:
    from pheasant.sync.connectors import connector_for_source

    engine = _web_engine(tmp_path, flaky_site.base, ["only"])
    try:
        flaky_site.broken = {"only"}
        flaky_site.codes = {"only": 403}
        source = engine.config.sources[0]
        connector = connector_for_source(source, engine.state)
        [item] = list(connector.list_items())
        done, payload = engine._remote_precheck(connector, source, "incremental", {}, 0, item)
        assert payload is None
        assert done is not None and done.skipped
        assert done.read_status == 403
        assert "403" in (done.read_error or "")
    finally:
        engine.close()


def test_a_page_that_answers_503_still_fails_the_pass(
    tmp_path: Path, flaky_site: _FlakySite
) -> None:
    engine = _web_engine(tmp_path, flaky_site.base, ["only"])
    try:
        flaky_site.broken = {"only"}
        flaky_site.codes = {"only": 503}
        with pytest.raises(RuntimeError, match="could not read any of the 1 item"):
            engine.sync_source("site", "incremental")
    finally:
        engine.close()


def test_two_urls_that_reduce_to_one_path_are_two_artifacts(
    tmp_path: Path, flaky_site: _FlakySite
) -> None:
    pages = ["one", "one/", "%E3%81%82", "%E3%81%84", "two"]
    engine = _web_engine(tmp_path / "site", flaky_site.base, pages)
    try:
        full = engine.sync_source("site", "full")
        assert full.status == "healthy" and full.indexed_artifacts == len(pages)
        paths = sorted(
            str(r["relative_path"])
            for r in engine.state.rows("SELECT relative_path FROM artifacts")
        )
        assert len(set(paths)) == len(pages), paths
        assert any(p.endswith("/two.txt") for p in paths), "an unshared path moved"
        after_full = _site_state(engine)
        assert engine.sync_source("site", "incremental").indexed_artifacts == 0
        assert _site_state(engine) == after_full, "a re-sync rewrote a shared artifact"
    finally:
        engine.close()


def _document_engine(tmp_path: Path) -> SyncEngine:
    from pheasant.ingestion.pdf_write import text_pdf

    docs = tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    (docs / "tariff.pdf").write_bytes(
        text_pdf([["Kestrel transmission tariff", "Clause one sets the rate."]])
    )
    (docs / "notes.md").write_text("# Notes\n\nPlain text about cranes.\n", encoding="utf-8")
    code = tmp_path / "code"
    code.mkdir(exist_ok=True)
    (code / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "reader-change",
                "defaults": "standalone",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path),
                "exports_path": str(tmp_path / "exports"),
            },
            "sources": [
                {
                    "name": "docs",
                    "type": "document_folder",
                    "path": str(docs),
                    "include": ["**/*.pdf", "**/*.md"],
                },
                {
                    "name": "code",
                    "type": "document_folder",
                    "path": str(code),
                    "include": ["**/*.py"],
                },
            ],
        }
    )
    return SyncEngine(config)


def test_a_reader_change_rereads_document_sources_once_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.sync import fingerprint

    engine = _document_engine(tmp_path)
    try:
        monkeypatch.setattr(fingerprint, "document_text_pipeline", lambda: "pdf:mupdf")
        assert engine.sync_source("docs", "full").indexed_artifacts == 2
        assert engine.sync_source("code", "full").indexed_artifacts == 1
        assert engine.sync_source("docs", "incremental").indexed_artifacts == 0
        before = _state_shape(engine)

        monkeypatch.undo()
        assert engine.sync_source("docs", "incremental").indexed_artifacts == 2
        assert engine.sync_source("code", "incremental").indexed_artifacts == 0

        assert _state_shape(engine) == before
        assert engine.sync_source("docs", "incremental").indexed_artifacts == 0
    finally:
        engine.close()


def test_a_reader_change_finds_a_pdf_the_configuration_does_not_name(tmp_path: Path) -> None:
    from pheasant.sync.fingerprint import holds_documents, source_fingerprint

    engine = _document_engine(tmp_path)
    try:
        engine.sync_source("code", "full")
        code = next(s for s in engine.config.sources if s.name == "code")
        plain = source_fingerprint(code)
        assert source_fingerprint(code, holds_documents=False) == plain
        assert source_fingerprint(code, holds_documents=True) != plain
        assert holds_documents(engine.state, code) is False
        assert source_fingerprint(code, state=engine.state) == plain
        with engine.state.conn:
            engine.state.conn.execute(
                "UPDATE artifacts SET mime_type='application/pdf' WHERE source_id='code'"
            )
        assert holds_documents(engine.state, code) is True
        assert source_fingerprint(code, state=engine.state) != plain
    finally:
        engine.close()


def test_an_interrupted_reader_pass_is_not_recorded_as_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.sync import fingerprint
    from pheasant.sync.engine import SOURCE_SCOPE

    engine = _document_engine(tmp_path)
    scope = SOURCE_SCOPE.format(name="docs")
    try:
        monkeypatch.setattr(fingerprint, "document_text_pipeline", lambda: "pdf:mupdf")
        engine.sync_source("docs", "full")
        old = engine.state.get_fingerprint(scope)
        monkeypatch.undo()

        real = engine.state.set_fingerprint

        def dies_recording_the_source(name: str, *args: object, **kwargs: object) -> object:
            if name == scope:
                raise RuntimeError("killed before the pass was recorded")
            return real(name, *args, **kwargs)

        monkeypatch.setattr(engine.state, "set_fingerprint", dies_recording_the_source)
        try:
            engine.sync_source("docs", "incremental")
        except RuntimeError:
            pass
        assert engine.state.get_fingerprint(scope) == old
        monkeypatch.undo()
        assert engine.sync_source("docs", "incremental").indexed_artifacts == 2
        assert engine.sync_source("docs", "incremental").indexed_artifacts == 0
    finally:
        engine.close()


def test_chunk_order_sections_and_pages_resync_to_the_same_state(tmp_path: Path) -> None:
    pytest.importorskip("pypdfium2")
    from tests.test_chunk_provenance import _corpus, _engine, _guide, _shape

    workspace = tmp_path / "ws"
    _corpus(workspace)
    engine = _engine(tmp_path, "incremental", workspace)
    try:
        engine.sync_source("docs", "full")
        first = _shape(engine)
        pages = engine.state.rows("SELECT id, page_start, page_end FROM chunks ORDER BY id", ())
        assert engine.sync_source("docs", "incremental").indexed_artifacts == 0
        assert _shape(engine) == first
        (workspace / "guide.md").write_text(_guide(edited=True), encoding="utf-8")
        assert engine.sync_source("docs", "incremental").indexed_artifacts == 1
        edited = _shape(engine)
        unchanged_pdf = [row for row in pages if "birds.pdf" in row["id"]]
        assert unchanged_pdf == [
            row
            for row in engine.state.rows(
                "SELECT id, page_start, page_end FROM chunks ORDER BY id", ()
            )
            if "birds.pdf" in row["id"]
        ]
    finally:
        engine.close()
    reference = _engine(tmp_path, "full", workspace)
    try:
        reference.sync_source("docs", "full")
        assert edited == _shape(reference)
    finally:
        reference.close()


def test_a_follow_up_pass_runs_once_reads_the_index_and_never_chains(
    tmp_path: Path, monkeypatch
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "notes.md").write_text("# Notes\n\nrotation happens nightly\n", "utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "follow-up",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "sources": [
                {
                    "name": "docs",
                    "type": "document_folder",
                    "path": str(workspace),
                    "include": ["**/*.md"],
                }
            ],
        }
    )
    passes: list[dict] = []
    asking = {"value": True}
    real = sync_engine_module.connector_for_source

    def connector_for_source(source, state):
        connector = real(source, state)
        listed = connector.list_items

        def list_items():
            items = listed()
            hits = connector.region_searcher().search_context(
                config.knowledge_base_id, "rotation", max_results=5, source_name="docs"
            )["results"]
            passes.append({"following_up": connector.following_up, "found": len(hits)})
            connector.follow_up = asking["value"]
            return items

        connector.list_items = list_items
        return connector

    monkeypatch.setattr(sync_engine_module, "connector_for_source", connector_for_source)
    engine = SyncEngine(config)

    result = engine.sync_source("docs", "incremental")
    assert [entry["following_up"] for entry in passes] == [False, True]
    assert passes[0]["found"] == 0 and passes[1]["found"] >= 1
    assert result.details["follow_up"]["first_pass"]["indexed_artifacts"] >= 1
    assert (
        result.indexed_artifacts == result.details["follow_up"]["first_pass"]["indexed_artifacts"]
    )
    generation = engine.loaded_graph_generation

    asking["value"] = False
    passes.clear()
    again = engine.sync_source("docs", "incremental")
    assert [entry["following_up"] for entry in passes] == [False]
    assert "follow_up" not in again.details and again.indexed_artifacts == 0
    assert engine.loaded_graph_generation == generation
    engine.close()


def _private_rows(state: Any, source: str) -> list[tuple[str, str | None]]:
    from pheasant.persistence import workspace_scope

    with workspace_scope.system():
        return sorted(
            (str(r["id"]), r["private_owner"])
            for r in state.rows(
                "SELECT id, private_owner FROM chunks WHERE source_id = ?", (source,)
            )
        )


def test_resyncing_a_private_kb_keeps_its_rows_and_owner_stamps(region_private) -> None:
    tools, source = region_private
    before = _private_rows(tools.state, source)
    generation = tools.engine.graph_store.published_generation(tools.config.knowledge_base_id)[
        "generation_id"
    ]
    from pheasant.persistence import workspace_scope

    with workspace_scope.system():
        again = tools.engine.sync_source(source, "incremental")
    kb = tools.config.knowledge_base_id
    moved = tools.engine.graph_store.published_generation(kb)["generation_id"]
    with workspace_scope.system():
        full = tools.engine.sync_source(source, "full")
    assert again.status == "healthy" and again.details.get("indexed", 0) == 0
    assert moved == generation
    assert full.status == "healthy"
    assert before and {owner for _, owner in before} == {"dana@example.com"}
    assert _private_rows(tools.state, source) == before


def test_marking_and_unmarking_private_restores_the_same_state(region_private) -> None:
    from pheasant.persistence import private_scope

    tools, source = region_private
    before = _private_rows(tools.state, source)
    from pheasant.persistence import workspace_scope

    with workspace_scope.system():
        tools.state.conn.execute(
            "UPDATE knowledge_base_lifecycle SET visibility='everyone' WHERE kb_id = ?",
            (source.split("~")[0],),
        )
        tools.state.conn.commit()
    private_scope.invalidate()
    private_scope.restamp(tools.state, source_ids=[source])
    shared = _private_rows(tools.state, source)
    assert {owner for _, owner in shared} == {None}
    with workspace_scope.system():
        tools.state.conn.execute(
            "UPDATE knowledge_base_lifecycle SET visibility='private' WHERE kb_id = ?",
            (source.split("~")[0],),
        )
        tools.state.conn.commit()
    private_scope.invalidate()
    private_scope.restamp(tools.state, source_ids=[source])
    assert _private_rows(tools.state, source) == before
    assert [i for i, _ in shared] == [i for i, _ in before]


@pytest.fixture
def region_private(region):  # noqa: F811
    from tests.test_private_visibility import KB

    return region["tools"], f"{KB}~notes"


def test_a_rescued_pass_then_an_incremental_equals_a_full_sync(tmp_path: Path) -> None:
    pytest.importorskip("pheasant_capture")
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from pheasant.config.schema import PheasantConfig
    from pheasant.persistence import rescued_pages

    sign_in = b"<html><body><form><input type='password' name='pw'></form></body></html>"
    page = b"<html><body><p>public page about herons</p></body></html>"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/locked"):
                self.send_response(401)
                self.end_headers()
                return
            body = sign_in if self.path.startswith("/login") else page
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    urls = [f"{base}/open", f"{base}/login/1", f"{base}/locked/2"]
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "rescue-idempotency",
                "defaults": "standalone",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path),
                "exports_path": str(tmp_path / "exports"),
            },
            "ingestion": {"extractor": {"html_text": True}},
            "sources": [
                {
                    "name": "web",
                    "type": "web_collection",
                    "urls": urls,
                    "connector": {"allow_experimental": True},
                    "sync": {"on_startup": False},
                }
            ],
        }
    )
    engine = SyncEngine(config)

    def state_of() -> list[dict]:
        rows = engine.state.rows(
            "SELECT a.id, a.sha256, COUNT(c.id) AS chunks FROM artifacts a LEFT JOIN chunks c "
            "ON c.artifact_id = a.id WHERE a.source_id = ? GROUP BY a.id, a.sha256 ORDER BY a.id",
            ("web",),
        )
        return [dict(r) for r in rows]

    try:
        engine.sync_source("web", "incremental")
        assert len(state_of()) == 1
        for url in urls[1:]:
            rescued_pages.put(
                engine.state,
                source_id="web",
                url=url,
                content=f"<html><body><p>rescued text of {url}</p></body></html>",
                mime_type="text/html",
                job_id="bj-test",
                job_pages=2,
                principal="dana@example.com",
                rescued_by="dana",
                rescued_at="2026-12-21T22:15:00Z",
            )
        rescued = engine.sync_source("web", "incremental")
        after_rescue = state_of()
        again = engine.sync_source("web", "incremental")
        incremental = state_of()
        engine.sync_source("web", "full")
        full = state_of()
    finally:
        engine.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert rescued.indexed_artifacts == 2
    assert len(after_rescue) == 3
    assert again.indexed_artifacts == 0
    assert after_rescue == incremental == full


def test_pasted_image_data_is_never_indexed_as_prose(tmp_path: Path) -> None:
    import base64
    import random

    payload = base64.b64encode(random.Random(3).randbytes(60_000)).decode()
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "guide.md").write_text(
        "# Guide\n\nRetention is ninety days.\n\n"
        f"![chart](data:image/png;base64,{payload})\n\n"
        f"[download](data:application/pdf;name=a.pdf;base64,{payload})\n\n"
        "## After\n\nThe Audit Service keeps every record.\n"
    )
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "inline",
                "defaults": "standalone",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "sources": [
                {
                    "name": "docs",
                    "type": "repository",
                    "path": str(workspace),
                    "include": ["**/*.md"],
                }
            ],
        }
    )
    engine = SyncEngine(config)
    try:
        engine.sync_source("docs", "incremental")
        rows = engine.state.rows("SELECT text, start_line, heading_path FROM chunks ORDER BY id")
        text = "\n".join(str(row["text"]) for row in rows)
        assert "ninety days" in text and "Audit Service keeps every record" in text
        assert payload[:200] not in text and len(text) < 2_000
        nodes = [
            str(row["node_id"]) for row in engine.state.rows("SELECT node_id FROM graph_nodes")
        ]
        assert not [node for node in nodes if "data-" in node or "base64" in node], nodes
    finally:
        engine.close()


def test_unchanged_parallel_scan_has_bounded_lookahead():
    from pheasant.sync.connectors import ConnectorItem

    config = PheasantConfig()
    config.sync.concurrency.max_parallel_files = 2
    config.sync.concurrency.file_executor = "thread"
    seen = []

    def decide(mode, artifacts, position, item):
        seen.append(position)
        return position

    engine = SimpleNamespace(config=config, _decide_before_read=decide)
    items = [ConnectorItem(str(i), "a.txt", "a") for i in range(1000)]
    stream = SyncEngine._prepared_items(
        engine,
        SimpleNamespace(connector_type="web"),
        SimpleNamespace(name="bounded"),
        "incremental",
        {},
        None,
        items,
    )
    assert next(stream) == 1
    assert 1 <= len(seen) <= 4
    assert list(stream) == list(range(2, 1001))
