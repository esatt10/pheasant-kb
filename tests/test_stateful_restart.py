from __future__ import annotations

from pathlib import Path

from pheasant.config.loader import load_config
from pheasant.sync.engine import SyncEngine
from pheasant.sync.fingerprint import (
    EMBEDDING_SCOPE,
    SOURCE_SCOPE,
    embedding_change,
    embedding_fingerprint,
    source_fingerprint,
)
from tests.conftest import CONFIG_TEMPLATE


def _render_config(tmp_path: Path, name: str, workspace: Path) -> Path:
    base = tmp_path / name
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


def _engine(config_file: Path) -> SyncEngine:
    return SyncEngine(load_config(config_file))


def _persisted(engine: SyncEngine):
    return engine.graph_store.load(engine.config.knowledge_base_id)


def _lose_the_graph(engine: SyncEngine) -> None:
    kb = engine.config.knowledge_base_id
    if engine.graph_store.rows is not None:
        for table in ("graph_nodes", "graph_edges", "graph_generations"):
            engine.state.execute(f"DELETE FROM {table} WHERE kb_id=?", (kb,))
        return
    engine.graph_store.graph_path(kb).unlink()


def test_restart_reindexes_nothing_and_keeps_the_graph(tmp_path, workspace_copy) -> None:
    config_file = _render_config(tmp_path, "restart", workspace_copy)

    first = _engine(config_file)
    try:
        indexed = sum(result.indexed_artifacts for result in first.startup())
        nodes = first.graph_builder.graph.number_of_nodes()
        assert indexed > 0
    finally:
        first.close()

    second = _engine(config_file)
    try:
        assert second.graph_builder.graph.number_of_nodes() == nodes, "graph did not survive"
        results = second.startup()
        assert results, "startup did not sync the on_startup sources"
        assert sum(r.indexed_artifacts for r in results) == 0, "a restart re-indexed content"
        assert sum(r.skipped_artifacts for r in results) == indexed
        assert second.graph_builder.graph.number_of_nodes() == nodes
    finally:
        second.close()


def test_changing_what_a_source_indexes_forces_a_full_pass(tmp_path, workspace_copy) -> None:
    config_file = _render_config(tmp_path, "fp", workspace_copy)
    engine = _engine(config_file)
    try:
        engine.sync_source("pheasant-repo", "full")
        source = engine._source("pheasant-repo")
        stored = engine.state.get_fingerprint(SOURCE_SCOPE.format(name="pheasant-repo"))
        assert stored == source_fingerprint(engine.config.effective_source(source))

        engine.config.assistant.model = "some-other-model"
        assert engine.sync_source("pheasant-repo", "incremental").indexed_artifacts == 0

        source.chunking.max_chars = int(source.chunking.max_chars) // 2
        result = engine.sync_source("pheasant-repo", "incremental")
        assert result.indexed_artifacts > 0, "re-chunking did not re-index"
        assert engine.state.get_fingerprint(SOURCE_SCOPE.format(name="pheasant-repo")) != stored
    finally:
        engine.close()


def test_graph_and_manifest_are_checkpointed_mid_sync(tmp_path, workspace_copy) -> None:
    config_file = _render_config(tmp_path, "ckpt", workspace_copy)
    engine = _engine(config_file)
    try:
        engine.config.storage.graph_checkpoint_seconds = 0
        engine.sync_source("pheasant-repo", "full")
        saved = _persisted(engine)
        assert saved.number_of_nodes() == engine.graph_builder.graph.number_of_nodes()

        engine.graph_builder.upsert_node("late:node", "concept", "late", {})
        engine._graph_dirty = True
        manifest = {"source_id": "pheasant-repo", "artifacts": {"late.md": {"sha256": "a" * 64}}}
        assert engine.checkpoint_graph("pheasant-repo", manifest) is True

        assert _persisted(engine).has_node("late:node")
        assert "late.md" in engine.manifests.load("pheasant-repo").get("artifacts", {})
        assert engine.checkpoint_graph("pheasant-repo", manifest) is False
    finally:
        engine.close()


def test_repair_heals_a_graph_gap_without_re_reading_everything(tmp_path, workspace_copy) -> None:
    config_file = _render_config(tmp_path, "gap", workspace_copy)
    engine = _engine(config_file)
    try:
        indexed = engine.sync_source("pheasant-repo", "full").indexed_artifacts
        assert indexed > 0
        _lose_the_graph(engine)
    finally:
        engine.close()

    recovered = _engine(config_file)
    try:
        assert recovered.graph_builder.graph.number_of_nodes() <= 1
        assert recovered._graph_gap("pheasant-repo") is True
        recovered.startup()
        assert recovered._graph_gap("pheasant-repo") is False
        rows = recovered.state.rows("SELECT id FROM artifacts WHERE source_id='pheasant-repo'")
        for row in rows:
            assert recovered.graph_builder.graph.has_node(str(row["id"]))
    finally:
        recovered.close()

    settled = _engine(config_file)
    try:
        assert sum(r.indexed_artifacts for r in settled.startup()) == 0
    finally:
        settled.close()


def test_embedding_transitions_are_classified() -> None:
    assert embedding_change("abc", "abc") == "none"
    assert embedding_change(None, "abc") == "introduced"
    assert embedding_change("disabled", "abc") == "introduced"
    assert embedding_change("abc", "xyz") == "invalidated"
    assert embedding_change("abc", "disabled") == "disabled"


def test_embedding_dimension_change_re_embeds_without_re_reading(tmp_path, workspace_copy) -> None:
    config_file = _render_config(tmp_path, "embed", workspace_copy)
    engine = _engine(config_file)
    try:
        engine.config.search.embeddings.enabled = True
        engine.config.search.embeddings.provider = "stub"
        engine.config.search.embeddings.dimensions = 8
        engine.config.search.vector_store.provider = "numpy"
        from pheasant.search.vector_store import vector_indexer_from_config

        engine.vectors = vector_indexer_from_config(engine.config)
        assert engine.vectors is not None

        engine.sync_source("pheasant-repo", "full")
        first = engine.reconcile_embeddings()
        assert first["change"] == "introduced"
        assert engine.state.get_fingerprint(EMBEDDING_SCOPE) == embedding_fingerprint(engine.config)

        assert engine.reconcile_embeddings() == {"change": "none", "embedded": 0, "dropped": False}

        workspace_copy.rename(workspace_copy.with_name("moved-away"))
        engine.config.search.embeddings.dimensions = 16
        engine.vectors = vector_indexer_from_config(engine.config)
        report = engine.reconcile_embeddings()
        assert report["change"] == "invalidated"
        assert report["dropped"] is True
        assert report["embedded"] > 0
    finally:
        engine.close()
