from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pheasant.capacity import (
    NODES_PER_FILE,
    Projection,
    fleet_for,
    project,
    recommend_memory,
)
from pheasant.config.schema import PheasantConfig
from pheasant.sync.engine import SyncEngine


def _config(
    tmp_path: Path,
    *,
    state_name: str = "state",
    files: int = 4,
    graph_format: str = "rows",
) -> PheasantConfig:
    workspace = tmp_path / f"workspace-{state_name}"
    workspace.mkdir(parents=True, exist_ok=True)
    for index in range(files):
        (workspace / f"note-{index}.md").write_text(
            f"# Note {index}\n\n"
            f"The deployment gateway rotates credentials nightly.\n"
            f"Marker{index} identifies this document uniquely.\n",
            encoding="utf-8",
        )
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "capacity",
                "state_path": str(tmp_path / state_name),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / f"{state_name}-exports"),
            },
            "storage": {"graph_snapshots": False, "graph_format": graph_format},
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


def _counts(engine: SyncEngine) -> dict[str, int]:
    def one(sql: str) -> int:
        rows = engine.state.rows(sql, ())
        return int(rows[0]["c"]) if rows else 0

    return {
        "artifacts": one("SELECT COUNT(*) AS c FROM artifacts"),
        "chunks": one("SELECT COUNT(*) AS c FROM chunks"),
        "fts": one("SELECT COUNT(*) AS c FROM chunks_fts"),
        "symbols": one("SELECT COUNT(*) AS c FROM symbols"),
        "terms": one("SELECT COUNT(*) AS c FROM artifact_terms"),
    }


def test_a_second_full_sync_does_not_duplicate_rows(tmp_path: Path) -> None:
    engine = SyncEngine(_config(tmp_path, state_name="twice", files=6))
    try:
        engine.sync_source("docs", "full")
        first = _counts(engine)
        engine.sync_source("docs", "full")
        second = _counts(engine)
    finally:
        engine.close()

    assert first["artifacts"] == 6
    assert first["chunks"] > 0
    assert second == first, "a second full sync changed the row counts"


def test_search_returns_each_document_once_after_a_resync(tmp_path: Path) -> None:
    from pheasant.search.hybrid import HybridSearch
    from pheasant.search.text_store import SearchStore

    engine = SyncEngine(_config(tmp_path, state_name="dedupe", files=5))
    try:
        engine.sync_source("docs", "full")
        engine.sync_source("docs", "full")
        searcher = HybridSearch(SearchStore(engine.state))
        results = searcher.search_context(engine.config.knowledge_base_id, "Marker3", "text", 10)[
            "results"
        ]
    finally:
        engine.close()

    paths = [result.get("relative_path") for result in results]
    assert paths.count("note-3.md") == 1, f"duplicate hits after a re-sync: {paths}"


def test_an_incremental_sync_still_replaces_changed_content(tmp_path: Path) -> None:
    from pheasant.search.hybrid import HybridSearch
    from pheasant.search.text_store import SearchStore

    config = _config(tmp_path, state_name="incremental", files=3)
    engine = SyncEngine(config)
    try:
        engine.sync_source("docs", "full")
        before = _counts(engine)

        target = Path(config.sources[0].path) / "note-1.md"
        target.write_text(
            "# Note 1\n\nCompletelyDifferentContent about failover drills.\n", encoding="utf-8"
        )
        engine.sync_source("docs", "incremental")
        after = _counts(engine)

        searcher = HybridSearch(SearchStore(engine.state))
        kb = engine.config.knowledge_base_id
        stale = searcher.search_context(kb, "Marker1", "text", 10)["results"]
        fresh = searcher.search_context(kb, "CompletelyDifferentContent", "text", 10)["results"]
    finally:
        engine.close()

    assert after["artifacts"] == before["artifacts"]
    assert not [hit for hit in stale if hit.get("relative_path") == "note-1.md"], (
        "the edited file's old content is still searchable"
    )
    assert [hit for hit in fresh if hit.get("relative_path") == "note-1.md"], (
        "the edited file's new content was not indexed"
    )


def test_repair_mode_does_not_take_the_fresh_path(tmp_path: Path) -> None:
    engine = SyncEngine(_config(tmp_path, state_name="repair", files=4))
    try:
        engine.sync_source("docs", "full")
        before = _counts(engine)
        engine.sync_source("docs", "repair")
        after = _counts(engine)
    finally:
        engine.close()

    assert after == before, "repair duplicated rows"


def test_a_full_sync_takes_the_fresh_path_and_an_incremental_one_does_not(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from pheasant.persistence.state_store import StateStore

    seen: list[bool] = []
    original = StateStore.replace_artifact_chunks

    def spy(self, artifact, chunks, *, fresh=False, on_batch=None):  # type: ignore[no-untyped-def]
        seen.append(fresh)
        return original(self, artifact, chunks, fresh=fresh, on_batch=on_batch)

    monkeypatch.setattr(StateStore, "replace_artifact_chunks", spy)

    config = _config(tmp_path, state_name="fastpath", files=3)
    engine = SyncEngine(config)
    try:
        engine.sync_source("docs", "full")
        full_calls = list(seen)
        seen.clear()

        target = Path(config.sources[0].path) / "note-0.md"
        target.write_text("# Note 0\n\nEditedContent here.\n", encoding="utf-8")
        engine.sync_source("docs", "incremental")
        incremental_calls = list(seen)
    finally:
        engine.close()

    assert full_calls and all(full_calls), "a full sync did not use the fresh fast path"
    assert incremental_calls, "the incremental sync wrote nothing"
    assert not any(incremental_calls), "an incremental sync skipped the deletes it needs"


def test_the_fresh_flag_is_off_by_default(tmp_path: Path) -> None:
    import inspect

    from pheasant.persistence.state_store import StateStore

    signature = inspect.signature(StateStore.replace_artifact_chunks)
    assert signature.parameters["fresh"].default is False
    assert signature.parameters["fresh"].kind is inspect.Parameter.KEYWORD_ONLY


def test_a_projection_reports_every_axis_a_sizing_decision_needs(tmp_path: Path) -> None:
    projection = project(10_000, corpus_bytes=50 * 1024 * 1024)

    assert isinstance(projection, Projection)
    assert projection.nodes == int(10_000 * NODES_PER_FILE)
    assert projection.rss_bytes > 0
    assert projection.state_bytes > 0
    assert projection.index_seconds > 0
    assert projection.recommended_memory.endswith("Gi")
    assert projection.shards == 1


def test_a_projection_without_a_byte_count_reports_only_what_files_can_tell_it() -> None:
    from pheasant.capacity import GRAPH_ROW_BYTES_PER_NODE

    projection = project(1_000)
    assert projection.state_bytes == projection.nodes * GRAPH_ROW_BYTES_PER_NODE
    assert projection.rss_bytes > 0


def test_chunks_are_projected_from_bytes_not_from_file_count() -> None:
    files = 1_000
    small = project(files, corpus_bytes=1_000 * 3_000, embedding_dimensions=768)
    large = project(files, corpus_bytes=1_000 * 30_000, embedding_dimensions=768)

    assert large.chunks > small.chunks * 5
    assert large.state_bytes > small.state_bytes * 5

    assert project(500, corpus_bytes=10).chunks == 500


def test_embeddings_add_vector_bytes_and_a_stated_unknown() -> None:
    without = project(5_000, corpus_bytes=10 * 1024 * 1024)
    with_vectors = project(5_000, corpus_bytes=10 * 1024 * 1024, embedding_dimensions=1536)

    assert with_vectors.state_bytes > without.state_bytes
    assert any("embedding" in warning for warning in with_vectors.warnings)
    assert not without.warnings


def test_an_oversized_corpus_is_told_to_shard() -> None:
    projection = project(500_000)

    assert projection.shards > 1
    assert any("shard plan" in warning for warning in projection.warnings)


def test_recommended_memory_has_headroom_and_lands_on_a_real_size() -> None:
    ladder = {"0.5Gi", "1Gi", "2Gi", "4Gi", "6Gi", "8Gi", "12Gi", "16Gi", "24Gi", "32Gi", "48Gi"}
    for files in (100, 1_000, 10_000, 50_000, 150_000):
        projection = project(files)
        assert projection.recommended_memory in ladder
        headroom = float(projection.recommended_memory.rstrip("Gi")) * (1024**3)
        assert headroom >= projection.rss_bytes


def test_the_fleet_recommendation_matches_the_shard_count() -> None:
    small = fleet_for(5_000)
    assert small["shards"] == 1
    assert small["indexers"] == 1
    assert small["single_container_is_enough"] is True
    assert small["workers"] == 0

    large = fleet_for(600_000)
    assert large["shards"] > 1
    assert large["indexers"] == large["shards"]
    assert large["workers"] > 0
    assert large["single_container_is_enough"] is False


def test_recommend_memory_is_monotonic() -> None:
    sizes = [recommend_memory(project(files).rss_bytes) for files in (1_000, 10_000, 100_000)]
    values = [float(size.rstrip("Gi")) for size in sizes]
    assert values == sorted(values)


MEASURED = [
    (4000, 21_826_890, 10.37, 106_004_480, 12_003),
    (8000, 43_654_890, 21.23, 213_090_304, 24_003),
]


@pytest.mark.parametrize(
    ("files", "corpus_bytes", "seconds", "state_bytes", "graph_nodes"), MEASURED
)
def test_the_projection_matches_what_was_actually_measured(
    files: int, corpus_bytes: int, seconds: float, state_bytes: int, graph_nodes: int
) -> None:
    projection = project(files, corpus_bytes, nodes=graph_nodes)

    disk_error = abs(projection.state_bytes - state_bytes) / state_bytes
    assert disk_error < 0.15, f"state projection off by {disk_error:.0%}"

    assert 0.25 < projection.index_seconds / seconds < 4.0


def test_index_time_is_projected_as_linear_in_file_count() -> None:
    small = project(1_000).index_seconds
    large = project(100_000).index_seconds
    assert large == pytest.approx(small * 100, rel=1e-6)


def test_scan_reports_a_projection(tmp_path: Path) -> None:
    engine = SyncEngine(_config(tmp_path, state_name="scan", files=5))
    try:
        report = engine.scan_source("docs")
    finally:
        engine.close()

    projection = report["projection"]
    assert projection["files"] == 5
    assert projection["graph_nodes"] > 0
    assert projection["projected_state_gb"] >= 0
    assert projection["recommended_memory"].endswith("Gi")
    assert projection["corpus_bytes"] > 0
    assert projection["projected_state_bytes"] > 0


def test_scan_projects_vectors_only_when_embeddings_are_on(tmp_path: Path) -> None:
    config = _config(tmp_path, state_name="scan-vec", files=5)
    engine = SyncEngine(config)
    try:
        without = engine.scan_source("docs")["projection"]
    finally:
        engine.close()

    config.search.embeddings.enabled = True
    config.search.embeddings.dimensions = 1536
    engine = SyncEngine(config)
    try:
        with_vectors = engine.scan_source("docs")["projection"]
    finally:
        engine.close()

    assert with_vectors["projected_state_bytes"] > without["projected_state_bytes"]


def test_the_capacity_sweep_runs_and_reports_every_axis() -> None:
    from pheasant.sync.benchmark import run_capacity

    report = run_capacity(sizes=(20, 40), lines=10)

    assert [point["files"] for point in report["points"]] == [20, 40]
    for point in report["points"]:
        for key in (
            "seconds_per_1k_files",
            "nodes_per_file",
            "chunks_per_file",
            "state_bytes",
            "state_breakdown_bytes",
        ):
            assert point[key] is not None, f"{key} missing"
    assert report["caveats"], "a sweep with a synthetic fixture must state its caveats"
    assert report["model"]["nodes_per_file"] == NODES_PER_FILE
