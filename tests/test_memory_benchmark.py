from __future__ import annotations

from pathlib import Path

import pytest

from pheasant.artifacts.benchmark import (
    MemoryBenchSpec,
    RedundancyBenchSpec,
    generate_cases,
    run_memory_recall_benchmark,
    run_memory_redundancy_benchmark,
)
from pheasant.config.loader import load_config
from pheasant.mcp_server.tools import PheasantTools

CI_SPEC = MemoryBenchSpec(n_facts=12, n_distractors=40, n_updates=4, n_abstain=4, n_sync_probes=3)
CI_REDUNDANCY_SPEC = RedundancyBenchSpec(n_facts=6, seed=99)


def _tools(tmp_path: Path, *, compaction_enabled: bool = False) -> PheasantTools:
    (tmp_path / "memory").mkdir(exist_ok=True)
    config_path = tmp_path / "pheasant.yaml"
    config_path.write_text(
        f"""pheasant:
  name: membench
  state_path: {tmp_path / "state"}
  exports_path: {tmp_path / "exports"}
  workspace_root: {tmp_path}
sync:
  watcher:
    enabled: false
  scheduler:
    enabled: false
memory:
  compaction_enabled: {"true" if compaction_enabled else "false"}
sources:
  - name: agent-memory
    type: memory
    path: memory
""",
        encoding="utf-8",
    )
    return PheasantTools(load_config(config_path))


def test_case_generation_is_deterministic() -> None:
    assert generate_cases(CI_SPEC) == generate_cases(CI_SPEC)
    assert generate_cases(MemoryBenchSpec(seed=7)) != generate_cases(MemoryBenchSpec(seed=8))


def test_memory_recall_benchmark_meets_thresholds(tmp_path: Path) -> None:
    tools = _tools(tmp_path)
    try:
        report = run_memory_recall_benchmark(tools, CI_SPEC)
    finally:
        tools.engine.close()
    assert report.recall_at_k >= 0.9, report.as_dict()
    assert report.update_accuracy >= 0.9, report.as_dict()
    assert report.stale_leak_rate == 0.0, report.as_dict()
    assert report.abstention_accuracy >= 0.9, report.as_dict()
    assert report.write_latency_sync_ms > 0.0, report.as_dict()


def test_natural_language_question_ranks_the_right_memory_first(tmp_path: Path) -> None:
    tools = _tools(tmp_path)
    try:
        record = tools.memory_write(
            "membench", "The paydb failover runbook lives in the ops vault.", scope="org"
        )["record"]
        for i in range(10):
            tools.memory_write("membench", f"Note {i}: the sprint review logged item.", scope="org")
        tools.sync_source("membench", "agent-memory", "incremental")
        results = tools.search_context(
            "membench", "where is the paydb failover runbook", mode="text", max_results=5
        )["results"]
        assert results, "natural-language question returned nothing"
        assert record["record_id"] in str(results[0].get("relative_path"))
    finally:
        tools.engine.close()


def test_benchmark_requires_a_memory_source(tmp_path: Path) -> None:
    config_path = tmp_path / "s.yaml"
    (tmp_path / "docs").mkdir()
    config_path.write_text(
        f"""pheasant:
  name: nomem
  state_path: {tmp_path / "state"}
  exports_path: {tmp_path / "exports"}
  workspace_root: {tmp_path}
sources:
  - name: notes
    type: document_folder
    path: docs
""",
        encoding="utf-8",
    )
    tools = PheasantTools(load_config(config_path))
    try:
        with pytest.raises(ValueError, match="memory"):
            run_memory_recall_benchmark(tools, CI_SPEC)
    finally:
        tools.engine.close()


def test_redundancy_benchmark_reports_zero_compaction_ratio_when_disabled(
    tmp_path: Path,
) -> None:
    tools = _tools(tmp_path, compaction_enabled=False)
    try:
        report = run_memory_redundancy_benchmark(tools, CI_REDUNDANCY_SPEC)
    finally:
        tools.engine.close()
    assert report.records_per_fact == 2.0, report.as_dict()
    assert report.reinforcement_ratio > 0.0, report.as_dict()
    assert report.compaction_ratio == 0.0, report.as_dict()


def test_redundancy_benchmark_collapses_paraphrases_when_compaction_enabled(
    tmp_path: Path,
) -> None:
    tools = _tools(tmp_path, compaction_enabled=True)
    try:
        report = run_memory_redundancy_benchmark(tools, CI_REDUNDANCY_SPEC)
    finally:
        tools.engine.close()
    assert report.records_per_fact == 1.0, report.as_dict()
    assert report.reinforcement_ratio > 0.0, report.as_dict()
    assert report.compaction_ratio > 0.0, report.as_dict()


def test_redundancy_benchmark_requires_a_memory_source(tmp_path: Path) -> None:
    config_path = tmp_path / "s.yaml"
    (tmp_path / "docs").mkdir()
    config_path.write_text(
        f"""pheasant:
  name: nomem
  state_path: {tmp_path / "state"}
  exports_path: {tmp_path / "exports"}
  workspace_root: {tmp_path}
sources:
  - name: notes
    type: document_folder
    path: docs
""",
        encoding="utf-8",
    )
    tools = PheasantTools(load_config(config_path))
    try:
        with pytest.raises(ValueError, match="memory"):
            run_memory_redundancy_benchmark(tools, CI_REDUNDANCY_SPEC)
    finally:
        tools.engine.close()
