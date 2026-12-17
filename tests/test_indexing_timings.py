"""Per-document indexing timings (`sync/doc_timing.py`, `services/indexing_timings.py`).

Every document a sync commits leaves one row with its stage timestamps; the
operation reads them back as p50/p95/p99 per stage, the same over HTTP and
MCP, and an answer is labelled with the latest indexing time of its cited documents.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import document_timings as store
from pheasant.services import indexing_timings as service
from pheasant.services.errors import ServiceError


def _config(tmp_path: Path) -> PheasantConfig:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    for index in range(3):
        (workspace / f"n{index}.md").write_bytes(
            f"# Note {index}\n\nThe gateway rotates keys.\n".encode()
        )
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "timings",
                "defaults": "standalone",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "sources": [{"name": "docs", "type": "markdown_folder", "path": str(workspace)}],
        }
    )


@pytest.fixture
def region(tmp_path: Path) -> PheasantTools:
    tools = PheasantTools(_config(tmp_path))
    tools.engine.sync_source("docs", "incremental")
    return tools


def _rows(tools: PheasantTools) -> list[Any]:
    return tools.state.rows(
        "SELECT * FROM document_timings WHERE source_id='docs' ORDER BY relative_path"
    )


def test_every_committed_document_gets_one_row(region: PheasantTools) -> None:
    rows = _rows(region)
    assert [r["relative_path"] for r in rows] == ["n0.md", "n1.md", "n2.md"]
    for row in rows:
        assert row["started_at"] and row["prepared_at"] and row["committed_at"]
        assert row["visible_at"] >= row["committed_at"] >= row["prepared_at"]
        # Nothing queued this sync: those stages are absent, not zero.
        assert row["enqueued_at"] is None and row["queue_ms"] is None
        assert row["total_ms"] is not None and row["total_ms"] >= 0


def test_an_unchanged_resync_commits_nothing_and_records_nothing(region: PheasantTools) -> None:
    before = len(_rows(region))
    region.engine.sync_source("docs", "incremental")
    assert len(_rows(region)) == before


def test_an_edit_records_its_document_only(region: PheasantTools, tmp_path: Path) -> None:
    (tmp_path / "workspace" / "n1.md").write_bytes(b"# Note 1\n\nThe gateway rotates hourly.\n")
    region.engine.sync_source("docs", "incremental")
    paths = [r["relative_path"] for r in _rows(region)]
    assert paths.count("n1.md") == 2 and paths.count("n0.md") == 1


def test_a_queued_task_carries_its_stages_into_the_row(
    region: PheasantTools, tmp_path: Path
) -> None:
    from pheasant.sync.queue import IndexTask

    (tmp_path / "workspace" / "n2.md").write_bytes(b"# Note 2\n\nEdited.\n")
    task = IndexTask(
        id="idx-edit",
        source_id="docs",
        payload={
            "_timing": {
                "enqueued_at": "2026-12-14T10:00:00.000Z",
                "claimed_at": "2026-12-14T10:00:01.500Z",
                "started_at": "2026-12-14T10:00:02.000Z",
                "priority": "live",
            }
        },
    )
    region.engine.apply_index_task(task)
    row = [r for r in _rows(region) if r["task_id"] == "idx-edit"]
    assert len(row) == 1
    row = row[0]
    assert row["relative_path"] == "n2.md" and row["priority"] == "live"
    assert row["queue_ms"] == pytest.approx(1500.0)
    assert row["lane_wait_ms"] == pytest.approx(500.0)
    assert row["change_seen_at"] == "2026-12-14T10:00:00.000Z"


def test_stage_durations_are_derived_from_what_is_known() -> None:
    row = store.build_row(
        kb_id="kb",
        source_id="s",
        relative_path="p",
        timing={"enqueued_at": "2026-12-14T00:00:00Z", "claimed_at": "2026-12-14T00:00:02Z"},
        prepared_at="2026-12-14T00:00:03Z",
        committed_at="2026-12-14T00:00:03.250Z",
        visible_at="2026-12-14T00:00:05Z",
    )
    assert row["queue_ms"] == 2000.0
    assert row["lane_wait_ms"] == 0.0  # started defaults to the claim
    assert row["prepare_ms"] == 1000.0
    assert row["commit_ms"] == 250.0
    assert row["visible_ms"] == 1750.0
    assert row["total_ms"] == 5000.0


def test_both_surfaces_give_one_answer_and_one_refusal(
    region: PheasantTools, tmp_path: Path
) -> None:
    kb = region.config.knowledge_base_id
    client = TestClient(create_app(region.config, config_path=str(tmp_path / "pheasant.yaml")))
    over_http = client.get("/indexing/timings", params={"knowledge_base": kb, "recent": 5})
    assert over_http.status_code == 200
    over_mcp = region.get_indexing_timings(kb, 24.0, None, 5)
    for payload in (over_http.json(), over_mcp):
        assert payload["documents"] == 3
        assert payload["stages"]["visible_ms"]["label"] == "Sync finalization"
        assert payload["stages"]["total_ms"]["label"] == "Change to sync end"
        assert "wait_for_visible" in payload["note"]
        assert payload["stages"]["commit_ms"]["count"] == 3
        assert payload["stages"]["queue_ms"]["p50"] is None
        assert [s["source"] for s in payload["sources"]] == ["docs"]
        assert len(payload["recent"]) == 3
    strip = lambda p: {k: v for k, v in p.items() if k != "since"}  # noqa: E731
    assert strip(over_http.json()) == strip(over_mcp)

    refused = client.get("/indexing/timings", params={"knowledge_base": kb, "hours": 0})
    with pytest.raises(ServiceError) as raised:
        region.get_indexing_timings(kb, 0)
    assert refused.status_code == 422
    assert refused.json()["detail"] == str(raised.value)


def test_an_answer_is_labelled_with_its_newest_cited_document(region: PheasantTools) -> None:
    context = SimpleNamespace(config=region.config, state=region.state)
    label = service.freshness(
        context,
        [
            {"source_id": "docs", "relative_path": "n0.md", "used": True},
            {"source_id": "docs", "relative_path": "n2.md", "used": True},
            {"source_id": "docs", "relative_path": "elsewhere.md", "used": False},
        ],
    )
    assert label is not None and label["documents"] == 2
    assert label["newest_source"] == "docs" and label["newest_visible_at"]
    assert service.freshness(context, []) is None


def test_an_answer_from_unindexed_evidence_still_says_how_fresh(region: PheasantTools) -> None:
    context = SimpleNamespace(config=region.config, state=region.state)
    # Every used passage is a page read live; an indexed one was cited too.
    label = service.freshness(
        context,
        [
            {"relative_path": "https://example.com/live", "used": True, "web": True},
            {"source_id": "docs", "relative_path": "n0.md", "used": False},
        ],
    )
    assert label is not None and label["documents"] == 1 and label["newest_path"] == "n0.md"
    # Nothing indexed at all: no time, and how many passages were read live.
    live = service.freshness(context, [{"relative_path": "https://example.com/a", "used": True}])
    assert live == {
        "newest_visible_at": None,
        "newest_source": None,
        "newest_path": None,
        "oldest_visible_at": None,
        "documents": 0,
        "live": 1,
    }
