from __future__ import annotations

from pathlib import Path

from pheasant.config.schema import PheasantConfig
from pheasant.graph import capacity
from pheasant.sync.engine import SyncEngine


def test_the_generated_graph_has_the_shape_a_real_corpus_produces() -> None:
    graph = capacity.build_graph(1_000)
    assert graph.number_of_nodes() > 0
    assert 6.0 <= graph.number_of_nodes() / 1_000 <= 6.5
    types = {attrs.get("type") for _id, attrs in graph.nodes(data=True)}
    assert {"chunk", "symbol", "file"} <= types
    _node_id, attrs = next(iter(graph.nodes(data=True)))
    assert attrs.get("relative_path") and attrs.get("summary")


def test_cost_per_node_is_flat_which_is_what_makes_the_table_interpolatable(
    tmp_path: Path,
) -> None:
    small = capacity.measure(500, tmp_path)
    large = capacity.measure(5_000, tmp_path)

    small_per_node = small["graph_bytes"] / small["nodes"]
    large_per_node = large["graph_bytes"] / large["nodes"]
    assert 0.7 <= large_per_node / small_per_node <= 1.4, (
        f"per-node cost is not flat: {small_per_node:.0f} -> {large_per_node:.0f} bytes"
    )
    assert small["nodes"] > 0 and small["edges"] > 0
    assert large["compressed_bytes"] < large["json_bytes"], "compression did nothing"
    assert large["load_seconds"] >= 0


def _config(tmp_path: Path, workspace: Path, max_nodes: int | None) -> PheasantConfig:
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "capacity",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "graph": {"max_nodes": max_nodes},
            "sync": {"watcher": {"enabled": False}, "scheduler": {"enabled": False}},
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


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "docs"
    workspace.mkdir(parents=True)
    for index in range(4):
        (workspace / f"note-{index}.md").write_text(
            f"# Note {index}\n\nBody about gateways and retries.\n", encoding="utf-8"
        )
    return workspace


def test_a_graph_past_max_nodes_reports_capacity_advice(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    engine = SyncEngine(_config(tmp_path, workspace, max_nodes=1))
    try:
        result = engine.sync_source("docs", "full")
    finally:
        engine.close()

    notice = result.details.get("capacity")
    assert notice is not None, "no capacity notice past the threshold"
    assert notice["nodes"] == result.graph_nodes
    assert notice["max_nodes"] == 1
    assert notice["projected_rss_bytes"] > 0
    assert notice["projected_rss_gb"] >= 0
    assert "region" in notice["advice"]
    assert result.status == "healthy"
    assert result.indexed_artifacts == 4


def test_a_graph_within_budget_says_nothing(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    engine = SyncEngine(_config(tmp_path, workspace, max_nodes=1_000_000))
    try:
        result = engine.sync_source("docs", "full")
    finally:
        engine.close()
    assert "capacity" not in result.details


def test_the_guardrail_can_be_switched_off(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    engine = SyncEngine(_config(tmp_path, workspace, max_nodes=None))
    try:
        result = engine.sync_source("docs", "full")
    finally:
        engine.close()
    assert "capacity" not in result.details


def test_the_default_threshold_matches_the_published_table() -> None:
    default = PheasantConfig().graph.max_nodes
    assert default == 1_500_000
    files_at_threshold = default / capacity.NODES_PER_FILE
    assert 230_000 <= files_at_threshold <= 250_000

    doc = Path("docs/how-to/capacity-planning.md").read_text(encoding="utf-8")
    assert "1.5M nodes" in doc
    assert "240,000 files" in doc


def test_checkpoint_interval_follows_youngs_formula() -> None:
    import math

    from pheasant.sync.engine import optimal_checkpoint_interval

    for save in (0.13, 1.32, 6.71, 19.91):
        interval = optimal_checkpoint_interval(
            save, mtbf_seconds=86_400, floor_seconds=60, ceiling_seconds=100_000
        )
        assert abs(interval - math.sqrt(2 * save * 86_400)) < 1.0
        assert save / interval < 0.05


def test_a_shorter_mtbf_checkpoints_more_often() -> None:
    from pheasant.sync.engine import optimal_checkpoint_interval

    stable = optimal_checkpoint_interval(
        10.0, mtbf_seconds=86_400, floor_seconds=60, ceiling_seconds=100_000
    )
    spot = optimal_checkpoint_interval(
        10.0, mtbf_seconds=3_600, floor_seconds=60, ceiling_seconds=100_000
    )
    assert spot < stable


def test_the_interval_is_bounded_at_both_ends() -> None:
    from pheasant.sync.engine import optimal_checkpoint_interval

    assert (
        optimal_checkpoint_interval(
            0.001, mtbf_seconds=86_400, floor_seconds=60, ceiling_seconds=1_800
        )
        == 60
    )
    assert (
        optimal_checkpoint_interval(
            600.0, mtbf_seconds=86_400, floor_seconds=60, ceiling_seconds=1_800
        )
        == 1_800
    )


def test_it_degrades_to_the_pre_35_4_behaviour_when_it_cannot_compute() -> None:
    from pheasant.sync.engine import optimal_checkpoint_interval

    assert (
        optimal_checkpoint_interval(
            0.0, mtbf_seconds=86_400, floor_seconds=60, ceiling_seconds=1_800
        )
        == 60
    )
    assert (
        optimal_checkpoint_interval(10.0, mtbf_seconds=0, floor_seconds=60, ceiling_seconds=1_800)
        == 60
    )
