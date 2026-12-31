from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import receipts as receipt_ledger
from pheasant.services import ingestion as ingestion_service
from pheasant.services import retrieval as retrieval_service
from pheasant.services import snapshots as snapshot_service
from pheasant.services.errors import ServiceError

pytestmark = pytest.mark.module_database

CORPUS = {
    "runbook.md": (
        "# Rotation runbook\n\nThe gateway rotates credentials nightly and the "
        "sidecar reloads without downtime.\n"
    ),
    "protocol.md": (
        "# Coordination protocol\n\nA region publishes a semantic contract "
        "derived from its own content.\n"
    ),
}


def _config(root: Path) -> PheasantConfig:
    workspace = root / "workspace"
    for relative, text in CORPUS.items():
        path = workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    payload: dict[str, Any] = {
        "pheasant": {
            "name": "readiness",
            "state_path": str(root / "state"),
            "workspace_root": str(workspace),
            "exports_path": str(root / "exports"),
        },
        "server": {"host": "127.0.0.1"},
        "storage": {"graph_snapshots": False},
        "readiness": {
            "enabled": True,
            "corpus_denylist": ["benchmark/*"],
            "latency_probe_queries": 6,
            "concurrency_probe_writers": 3,
            "concurrency_probe_items": 2,
        },
        "sources": [
            {
                "name": "docs",
                "type": "markdown_folder",
                "path": str(workspace),
                "include": ["**/*.md"],
            }
        ],
    }
    return PheasantConfig.model_validate(payload)


@pytest.fixture(scope="module")
def region(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("readiness")
    config = _config(root)
    tools = PheasantTools(config)
    tools.engine.sync_source("docs", "full")
    tools.engine.reload_graph()
    client = TestClient(create_app(config, config_path=str(root / "pheasant.yaml")))
    return {
        "config": config,
        "tools": tools,
        "services": tools.services,
        "client": client,
        "kb": config.knowledge_base_id,
    }


def _submit(region: dict[str, Any], *items: ingestion_service.SubmissionItem, **kwargs: Any):
    return ingestion_service.submit(
        region["services"],
        ingestion_service.SubmissionRequest(items=list(items), source_name="probe", **kwargs),
    )


def _item(path: str, text: str = "content", key: str | None = None):
    return ingestion_service.SubmissionItem(
        relative_path=path, content=text.encode("utf-8"), idempotency_key=key
    )


def test_three_writes_under_one_key_produce_one_receipt(region: dict[str, Any]) -> None:
    receipts = [
        _submit(region, _item("idem.md", "same bytes", key="k-idem"))["accepted"][0]
        for _ in range(3)
    ]
    assert len({receipt["receipt_id"] for receipt in receipts}) == 1
    assert len({receipt["artifact_id"] for receipt in receipts}) == 1
    assert receipts[-1]["submissions"] == 3


def test_crossing_the_index_barrier_is_not_a_submission(region: dict[str, Any]) -> None:
    submission = _submit(region, _item("barrier-count.md", "text", key="k-barrier"))
    key = submission["accepted"][0]["idempotency_key"]
    region["tools"].engine.sync_source("docs", "incremental")
    before = ingestion_service.ingest_status(region["services"], None, idempotency_key=key)[
        "receipts"
    ][0]
    ingestion_service.acknowledge_indexed(region["services"], None, None)
    after = ingestion_service.ingest_status(region["services"], None, idempotency_key=key)[
        "receipts"
    ][0]
    assert after["submissions"] == before["submissions"]


def _mark_indexed(region: dict[str, Any], receipt: dict[str, Any]) -> None:
    receipt_ledger.record(
        region["services"].state,
        kb_id=region["kb"],
        idempotency_key=receipt["idempotency_key"],
        submission_id=receipt["submission_id"],
        source_name=receipt["source_name"],
        now="2026-01-01T00:00:00Z",
        disposition="indexed",
        indexed_at="2026-01-01T00:00:00Z",
        artifact_id=receipt["artifact_id"],
        chunk_count=1,
        counts_as_submission=False,
    )


def test_a_known_key_landing_in_another_source_does_not_inherit_indexed(
    region: dict[str, Any],
) -> None:
    first = _submit(region, _item("moved.md", "moved bytes", key="k-moved"))["accepted"][0]
    _mark_indexed(region, first)
    again = _submit(region, _item("moved.md", "moved bytes", key="k-moved"))["accepted"][0]
    assert again["disposition"] == "indexed", "a retry into the same place un-crossed"

    moved = ingestion_service.submit(
        region["services"],
        ingestion_service.SubmissionRequest(
            items=[_item("moved.md", "moved bytes", key="k-moved")], source_name="probe-two"
        ),
    )["accepted"][0]
    assert moved["artifact_id"] != first["artifact_id"]
    assert moved["disposition"] == "accepted"
    assert moved["indexed_at"] is None and moved["chunk_count"] is None
    ingestion_service.acknowledge_indexed(region["services"], None, None)
    status = ingestion_service.ingest_status(region["services"], None, idempotency_key="k-moved")
    assert status["receipts"][0]["disposition"] == "accepted", "nothing in probe-two is indexed"


def test_new_bytes_under_a_known_key_are_not_indexed_yet(region: dict[str, Any]) -> None:
    first = _submit(region, _item("rewritten.md", "old bytes", key="k-rewritten"))["accepted"][0]
    _mark_indexed(region, first)
    rewritten = _submit(region, _item("rewritten.md", "new bytes", key="k-rewritten"))
    receipt = rewritten["accepted"][0]
    assert receipt["artifact_id"] == first["artifact_id"]
    assert receipt["disposition"] == "accepted"


def test_a_bad_item_rejects_itself_and_nothing_beside_it(region: dict[str, Any]) -> None:
    submission = _submit(
        region,
        _item("good-a.md", "alpha", key="k-good-a"),
        _item("empty.md", "", key="k-empty"),
        _item("good-b.md", "beta", key="k-good-b"),
    )
    assert len(submission["accepted"]) == 2
    assert len(submission["rejected"]) == 1
    rejected = submission["rejected"][0]
    assert rejected["error_code"] == "INVALID_REQUEST"
    assert rejected["retryable"] is False


def test_a_denylisted_path_is_refused_at_the_write(region: dict[str, Any]) -> None:
    submission = _submit(region, _item("benchmark/answers.md", "the answer is 42"))
    assert not submission["accepted"]
    assert submission["rejected"][0]["error_code"] == "CORPUS_DENYLISTED"


def test_reconciliation_names_silent_loss_rather_than_differencing_totals(
    region: dict[str, Any],
) -> None:
    clean = ingestion_service.reconcile(region["services"], None)
    assert clean["silent_loss"] == 0

    receipt_ledger.record(
        region["services"].state,
        kb_id=region["kb"],
        idempotency_key="k-phantom",
        submission_id="sub-phantom",
        source_name="probe",
        now="2026-01-01T00:00:00Z",
        disposition="indexed",
        artifact_id="file:probe:never-existed.md:branch=none",
    )
    dirty = ingestion_service.reconcile(region["services"], None)
    assert dirty["silent_loss"] == 1
    assert dirty["reconciled"] is False
    region["services"].state.execute(
        "DELETE FROM ingest_receipts WHERE idempotency_key=?", ("k-phantom",)
    )


def test_sealing_twice_over_an_unchanged_region_is_one_snapshot(
    region: dict[str, Any],
) -> None:
    first = snapshot_service.seal(region["services"], snapshot_service.SealRequest())
    second = snapshot_service.seal(region["services"], snapshot_service.SealRequest())
    assert first["snapshot_id"] == second["snapshot_id"]
    assert first["sealed_at"] == second["sealed_at"]


def test_a_pinned_search_refuses_rather_than_answering_from_a_moved_corpus(
    region: dict[str, Any],
) -> None:
    sealed = snapshot_service.seal(region["services"], snapshot_service.SealRequest())
    snapshot_id = sealed["snapshot_id"]
    answered = retrieval_service.search(
        region["services"],
        retrieval_service.SearchRequest(query="rotation", snapshot_id=snapshot_id),
    )
    assert answered["lineage"]["state"]["snapshot_id"] == snapshot_id
    assert answered["lineage"]["state"]["snapshot_current"] is True

    _submit(region, _item("drift.md", "a document that moves the corpus", key="k-drift"))
    region["tools"].engine.sync_source("docs", "incremental")
    (Path(region["config"].pheasant.workspace_root) / "drifted.md").write_text(
        "# Drifted\n\nNew content after the seal.\n", encoding="utf-8"
    )
    region["tools"].engine.sync_source("docs", "incremental")

    with pytest.raises(ServiceError) as refusal:
        retrieval_service.search(
            region["services"],
            retrieval_service.SearchRequest(query="rotation", snapshot_id=snapshot_id),
        )
    assert refusal.value.code == "SNAPSHOT_DRIFTED"
    assert refusal.value.retryable is False
    assert snapshot_id in str(refusal.value)


def test_an_unknown_snapshot_is_a_refusal_not_an_empty_answer(
    region: dict[str, Any],
) -> None:
    with pytest.raises(ServiceError) as refusal:
        snapshot_service.describe(region["services"], "kb-nonexistent")
    assert refusal.value.code == "UNKNOWN_SNAPSHOT"


def test_every_search_carries_the_lineage_the_specification_requires(
    region: dict[str, Any],
) -> None:
    payload = retrieval_service.search(
        region["services"],
        retrieval_service.SearchRequest(query="rotation", principal="user:probe"),
    )
    lineage = payload["lineage"]
    assert set(lineage) >= {"query_id", "knowledge_base", "state", "timing", "trace_id"}
    assert set(lineage["state"]) >= {
        "snapshot_id",
        "graph_generation",
        "ranking",
        "memory",
        "as_of",
        "principal",
        "acl_enforced",
        "criteria",
        "mode",
        "max_results",
    }
    assert set(lineage["timing"]) >= {"retrieval_ms", "truncated", "returned"}
    assert "bundle_id" in lineage["state"]["ranking"]
    assert "enabled" in lineage["state"]["memory"]


def test_the_query_id_is_content_addressed_and_clock_free(region: dict[str, Any]) -> None:
    request = retrieval_service.SearchRequest(query="rotation", max_results=5)
    first = retrieval_service.search(region["services"], request)["lineage"]["query_id"]
    second = retrieval_service.search(region["services"], request)["lineage"]["query_id"]
    assert first == second

    different = retrieval_service.search(
        region["services"],
        retrieval_service.SearchRequest(query="rotation", max_results=6),
    )["lineage"]["query_id"]
    assert different != first


def test_the_only_non_deterministic_part_of_a_search_response_is_its_timing_block(
    region: dict[str, Any],
) -> None:
    request = retrieval_service.SearchRequest(query="coordination protocol")
    first = retrieval_service.search(region["services"], request)
    second = retrieval_service.search(region["services"], request)
    for payload in (first, second):
        timing = payload["lineage"].pop("timing")
        assert set(timing) == {"retrieval_ms", "arms_ms", "truncated", "returned"}
        assert "text" in timing["arms_ms"]
        assert all(0 <= ms <= timing["retrieval_ms"] for ms in timing["arms_ms"].values())
        assert payload.pop("timings")["stages"]
    assert first == second


def test_both_surfaces_carry_the_same_lineage_state(region: dict[str, Any]) -> None:
    over_http = (
        region["client"]
        .post("/search", json={"query": "rotation", "mode": "hybrid", "max_results": 5})
        .json()
    )
    over_mcp = region["tools"].search_context(
        knowledge_base=region["kb"], query="rotation", mode="hybrid", max_results=5
    )
    http_state = dict(over_http["lineage"]["state"])
    mcp_state = dict(over_mcp["lineage"]["state"])
    assert http_state.pop("graph_generation")
    assert mcp_state.pop("graph_generation")
    assert http_state == mcp_state
    assert over_http["lineage"]["query_id"] == over_mcp["lineage"]["query_id"]


def test_a_refusal_carries_a_code_and_a_retryability_flag() -> None:
    from pheasant.services.errors import RegionBusy, SnapshotDrifted

    drifted = SnapshotDrifted("kb-x", ["corpus.content_manifest_digest"])
    busy = RegionBusy("a sync holds the lease")
    assert drifted.status == busy.status == 409
    assert drifted.retryable is False
    assert busy.retryable is True
    assert drifted.as_dict()["code"] == "SNAPSHOT_DRIFTED"


def test_http_carries_the_code_beside_the_unchanged_text(region: dict[str, Any]) -> None:
    response = region["client"].post("/search", json={"query": "x", "knowledge_base": "nope"})
    assert response.status_code == 404
    body = response.json()
    assert body["detail"] == "Unknown knowledge base: nope"
    assert body["code"] == "UNKNOWN_KNOWLEDGE_BASE"
    assert body["retryable"] is False


def test_the_predicted_artifact_id_matches_the_pipeline_s_own(region: dict[str, Any]) -> None:
    from pheasant.config.schema import SourceConfig, SourceType
    from pheasant.registry.source_registry import SourceRegistry

    submission = _submit(region, _item("predicted.md", "content", key="k-predicted"))
    predicted = submission["accepted"][0]["artifact_id"]
    tools = region["tools"]
    if not any(source.name == "probe" for source in tools.config.sources):
        source = SourceConfig(
            name="probe",
            type=SourceType.document_folder,
            path=Path(submission["directory"]),
            enabled=True,
        )
        SourceRegistry(tools.config, tools.state).register_source(source)
        tools.config.sources.append(source)
    tools.engine.sync_source("probe", "incremental")
    rows = region["services"].state.rows("SELECT id FROM artifacts WHERE id=?", (predicted,))
    assert rows, (
        f"the pipeline did not mint {predicted}. `services/ingestion._artifact_id` "
        "duplicates `ingestion/pipeline`'s grammar; one of them moved."
    )


def test_a_denylisted_file_in_a_folder_source_is_never_indexed(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    (workspace / "benchmark").mkdir(parents=True)
    (workspace / "ordinary.md").write_text("# Ordinary\n\nRegular content.\n", encoding="utf-8")
    (workspace / "benchmark" / "answers.md").write_text(
        "# Answer key\n\nThe answer is zarquon.\n", encoding="utf-8"
    )
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "denylist",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "readiness": {"enabled": True, "corpus_denylist": ["benchmark/*"]},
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
    tools = PheasantTools(config)
    try:
        result = tools.engine.sync_source("docs", "full")
        held = [
            str(row["relative_path"])
            for row in tools.state.rows("SELECT relative_path FROM artifacts", ())
        ]
    finally:
        tools.engine.close()

    assert "ordinary.md" in held
    assert not [path for path in held if path.startswith("benchmark/")]
    refused = result.details.get("refused") or []
    assert [entry["relative_path"] for entry in refused] == ["benchmark/answers.md"]
    assert refused[0]["pattern"] == "benchmark/*"
    assert result.details["refused_total"] == 1


def test_a_region_with_no_denylist_reports_no_refusals(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "ordinary.md").write_text("# Ordinary\n\nContent.\n", encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "no-denylist",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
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
    tools = PheasantTools(config)
    try:
        result = tools.engine.sync_source("docs", "full")
    finally:
        tools.engine.close()
    assert result.indexed_artifacts == 1
    assert "refused" not in result.details
    assert "refused_total" not in result.details


def test_the_submission_and_indexing_doors_enforce_one_rule() -> None:
    import inspect

    from pheasant.security import corpus_policy
    from pheasant.services.ingestion import check_denylist
    from pheasant.sync import engine as sync_engine

    assert "corpus_policy.denied_by" in inspect.getsource(check_denylist)
    engine = sync_engine.SyncEngine
    assert "corpus_policy.denied_by" in inspect.getsource(engine._decide_before_read)
    for door in (engine._prepare_item, engine._remote_precheck, engine._prepared_items):
        assert "self._decide_before_read(" in inspect.getsource(door), door.__name__
    assert corpus_policy.denied_by("benchmark/x.md", ["benchmark/*"]) == "benchmark/*"
    assert corpus_policy.denied_by("src/x.md", ["benchmark/*"]) is None
