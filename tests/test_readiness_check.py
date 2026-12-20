from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools

CORPUS = {
    "runbook.md": "# Rotation runbook\n\nThe gateway rotates credentials nightly.\n",
    "protocol.md": "# Coordination\n\nA region publishes a semantic contract.\n",
}


def _region(root: Path, *, configured: bool, dsn_env: str | None = None) -> PheasantConfig:
    workspace = root / "workspace"
    for relative, text in CORPUS.items():
        path = workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    sources: list[dict[str, Any]] = [
        {
            "name": "docs",
            "type": "markdown_folder",
            "path": str(workspace),
            "include": ["**/*.md"],
        }
    ]
    payload: dict[str, Any] = {
        "pheasant": {
            "name": "readiness-check",
            "state_path": str(root / "state"),
            "workspace_root": str(workspace),
            "exports_path": str(root / "exports"),
        },
        "server": {"host": "127.0.0.1"},
        "storage": {"graph_snapshots": False, **({"dsn_env": dsn_env} if dsn_env else {})},
        "readiness": {
            "enabled": True,
            "latency_probe_queries": 5,
            "concurrency_probe_writers": 3,
            "concurrency_probe_items": 2,
        },
        "sources": sources,
    }
    if configured:
        payload["readiness"]["corpus_denylist"] = ["benchmark/*", "*.answers.json"]
        payload["security"] = {"acl_enforced": True}
        memory_root = root / "state" / "memory"
        memory_root.mkdir(parents=True, exist_ok=True)
        sources.append({"name": "memory", "type": "memory", "path": str(memory_root)})
    return PheasantConfig.model_validate(payload)


def _run(config: PheasantConfig) -> dict[str, Any]:
    tools = PheasantTools(config)
    try:
        for source in config.sources:
            tools.engine.sync_source(source.name, "full")
        tools.engine.reload_graph()
        return tools.run_readiness_check()
    finally:
        tools.engine.close()


@pytest.fixture(scope="module")
def configured(
    tmp_path_factory: pytest.TempPathFactory, session_database_variable: Callable[[], str]
) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("ready")
    return _run(_region(root, configured=True, dsn_env=session_database_variable()))


@pytest.fixture(scope="module")
def bare(
    tmp_path_factory: pytest.TempPathFactory, session_database_variable: Callable[[], str]
) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("bare")
    return _run(_region(root, configured=False, dsn_env=session_database_variable()))


def test_a_configured_region_reaches_go(configured: dict[str, Any]) -> None:
    assert configured["summary"]["probes_skipped"] == {}
    assert configured["summary"]["probes_failed"] == []
    assert configured["verdict"] == "go", configured["summary"]
    for name, row in configured["gate_sets"].items():
        assert row["passed"] is True, (name, row["blocking_failures"], row["skipped"])


def test_the_core_gates_are_the_specification_s_core_boxes(
    configured: dict[str, Any],
) -> None:
    decided = {gate["gate_id"] for gate in configured["gate_sets"]["core"]["gates"]}
    assert decided >= {
        "service_identity",
        "mcp_discovery",
        "ingest_to_retrieval",
        "idempotency",
        "partial_failure",
        "index_barrier",
        "reconciliation",
        "snapshot_immutable",
        "retrieval_lineage",
        "resolve_result",
        "benchmark_contamination",
        "structured_errors",
        "performance_slo",
        "memory_state_visible",
    }


def test_an_underconfigured_region_says_which_box_is_unchecked(
    bare: dict[str, Any],
) -> None:
    assert bare["gate_sets"]["core"]["passed"] is None
    assert bare["gate_sets"]["memory"]["passed"] is None
    assert bare["verdict"] == "incomplete"

    core_reasons = " ".join(row["reason"] for row in bare["gate_sets"]["core"]["skipped"])
    assert "corpus_denylist" in core_reasons

    memory_reasons = " ".join(row["reason"] for row in bare["gate_sets"]["memory"]["skipped"])
    assert "memory source" in memory_reasons
    assert "acl_enforced" in memory_reasons

    assert bare["summary"]["probes_failed"] == []


def test_a_skipped_probe_is_never_counted_as_passed(bare: dict[str, Any]) -> None:
    skipped = bare["summary"]["probes_skipped"]
    assert skipped, "the bare region should skip the memory probes"
    for probe in bare["probes"]:
        if probe["probe_id"] in skipped:
            assert probe["passed"] is None
            assert probe["skipped_reason"]


def test_the_contract_reports_what_this_build_cannot_do(configured: dict[str, Any]) -> None:
    contract = configured["contract"]
    assert set(contract["unsupported"]) == {"temporal.corpus_as_of", "evidence.claim_stance"}
    for row in contract["capabilities"]:
        if row["status"] == "unsupported":
            assert row["detail"], f"{row['logical']} is unsupported with no reason"


def test_the_report_renders_failures_and_skips_before_passes(
    bare: dict[str, Any],
) -> None:
    from pheasant.readiness.runner import render_report

    text = render_report(bare)
    assert "**Verdict: INCOMPLETE**" in text
    assert "## core — INCOMPLETE" in text
    assert "## memory — INCOMPLETE" in text
    assert "not evaluated:" in text


def test_the_check_leaves_the_configured_sources_alone(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    from pheasant.readiness.probes import PROBE_SOURCE

    root = tmp_path_factory.mktemp("isolated")
    config = _region(root, configured=False)
    workspace = Path(config.pheasant.workspace_root)
    before = sorted(path.name for path in workspace.rglob("*.md"))
    _run(config)
    assert sorted(path.name for path in workspace.rglob("*.md")) == before

    tools = PheasantTools(config)
    try:
        rows = tools.state.rows(
            "SELECT DISTINCT s.name AS name FROM artifacts a "
            "JOIN sources s ON s.id = a.source_id ORDER BY s.name",
            (),
        )
    finally:
        tools.engine.close()
    names = {str(row["name"]) for row in rows}
    assert "docs" in names
    assert names <= {"docs", PROBE_SOURCE}


def test_the_http_surface_gates_the_check_on_opting_in(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    root = tmp_path_factory.mktemp("optin")
    config = _region(root, configured=False)
    config.readiness.enabled = False
    client = TestClient(create_app(config, config_path=str(root / "pheasant.yaml")))

    contract = client.get("/readiness/contract")
    assert contract.status_code == 200
    assert contract.json()["readiness_enabled"] is False

    refused = client.post("/readiness/check", json={})
    assert refused.status_code == 409
    assert "readiness.enabled" in refused.json()["detail"]
