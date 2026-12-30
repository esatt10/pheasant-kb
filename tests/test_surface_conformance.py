from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services.errors import ServiceError

pytestmark = pytest.mark.module_database

CORPUS = {
    "guide/deploy.md": (
        "# Deployment guide\n\n"
        "The gateway rotates credentials nightly. Restart the vault service "
        "after a rotation or the sidecar keeps a stale token.\n"
    ),
    "guide/search.md": (
        "# Search internals\n\n"
        "Hybrid retrieval fuses the text, vector and graph arms with "
        "reciprocal rank fusion.\n"
    ),
    "notes/rotation.md": (
        "# Rotation runbook\n\nCredential rotation runs at 02:00 UTC and the "
        "gateway reloads without downtime.\n"
    ),
}


@pytest.fixture(scope="module")
def region(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    return _build_region(tmp_path_factory.mktemp("conformance"))


@pytest.fixture
def disposable_region(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    return _build_region(tmp_path_factory.mktemp("conformance-mutable"))


def _build_region(root: Path) -> dict[str, Any]:
    workspace = root / "workspace"
    for relative, text in CORPUS.items():
        path = workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "conformance",
                "state_path": str(root / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(root / "exports"),
            },
            "server": {"host": "127.0.0.1"},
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
    tools.engine.sync_source("docs", "full")
    tools.engine.reload_graph()
    client = TestClient(create_app(config, config_path=str(root / "pheasant.yaml")))

    return {"config": config, "tools": tools, "client": client, "kb": config.knowledge_base_id}


def _http(region: dict[str, Any], method: str, path: str, **kwargs: Any) -> Any:
    response = getattr(region["client"], method)(path, **kwargs)
    assert response.status_code == 200, f"{path} -> {response.status_code}: {response.text}"
    return response.json()


@pytest.mark.parametrize(
    "query",
    ["credential rotation", "hybrid retrieval fusion", "vault sidecar token"],
)
def test_search_answers_identically_on_both_surfaces(region: dict[str, Any], query: str) -> None:
    over_http = _http(
        region, "post", "/search", json={"query": query, "mode": "hybrid", "max_results": 5}
    )
    over_mcp = region["tools"].search_context(region["kb"], query, "hybrid", 5)

    assert _identities(over_http) == _identities(over_mcp)
    assert over_http["counts"] == over_mcp["counts"]
    assert over_http.get("graph_generation") == over_mcp.get("graph_generation")


def test_search_criteria_apply_identically(region: dict[str, Any]) -> None:
    body = {
        "query": "rotation",
        "mode": "hybrid",
        "max_results": 3,
        "exclude_sources": ["nothing-matches-this"],
        "node_types": ["chunk"],
    }
    over_http = _http(region, "post", "/search", json=body)
    over_mcp = region["tools"].search_context(
        region["kb"],
        "rotation",
        "hybrid",
        3,
        exclude_sources=["nothing-matches-this"],
        node_types=["chunk"],
    )

    assert _identities(over_http) == _identities(over_mcp)
    assert over_http.get("criteria") == over_mcp.get("criteria")


def test_the_snapshot_pin_reaches_both_surfaces(region: dict[str, Any]) -> None:
    sealed = region["tools"].seal_snapshot(region["kb"], label="conformance")
    snapshot_id = sealed["snapshot_id"]

    over_http = _http(
        region,
        "post",
        "/search",
        json={"query": "rotation", "max_results": 3, "snapshot_id": snapshot_id},
    )
    over_mcp = region["tools"].search_context(
        region["kb"], "rotation", "hybrid", 3, snapshot_id=snapshot_id
    )

    assert _identities(over_http) == _identities(over_mcp)
    assert over_http["lineage"]["state"]["snapshot_id"] == snapshot_id
    assert over_mcp["lineage"]["state"]["snapshot_id"] == snapshot_id


def test_a_drifted_snapshot_is_refused_on_both_surfaces(
    disposable_region: dict[str, Any],
) -> None:
    tools = disposable_region["tools"]
    sealed = tools.seal_snapshot(disposable_region["kb"], label="drift")
    snapshot_id = sealed["snapshot_id"]

    workspace = Path(disposable_region["config"].pheasant.workspace_root)
    (workspace / "guide" / "arrived-later.md").write_text(
        "# Arrived later\n\nA document the sealed snapshot never saw.\n", encoding="utf-8"
    )
    tools.engine.sync_source("docs", "incremental")
    tools.engine.reload_graph()

    with pytest.raises(ServiceError) as over_mcp:
        tools.search_context(
            disposable_region["kb"], "rotation", "hybrid", 3, snapshot_id=snapshot_id
        )
    response = disposable_region["client"].post(
        "/search", json={"query": "rotation", "max_results": 3, "snapshot_id": snapshot_id}
    )

    assert response.status_code >= 400
    assert over_mcp.value.code == "SNAPSHOT_DRIFTED"
    assert over_mcp.value.retryable is False
    assert "corpus" in str(over_mcp.value), "the refusal names the section that moved"

    body = response.json()
    assert body["code"] == over_mcp.value.code
    assert body["retryable"] is over_mcp.value.retryable

    assert _drifted_sections(body["detail"], "corpus.") == _drifted_sections(
        str(over_mcp.value), "corpus."
    ), "one refusal, naming one drift"


def test_as_of_reaches_the_lineage_from_both_surfaces(region: dict[str, Any]) -> None:
    instant = "2020-01-01T00:00:00Z"
    over_http = _http(
        region, "post", "/search", json={"query": "rotation", "max_results": 3, "as_of": instant}
    )
    over_mcp = region["tools"].search_context(region["kb"], "rotation", "hybrid", 3, as_of=instant)

    assert over_http["lineage"]["state"]["as_of"] == instant
    assert over_mcp["lineage"]["state"]["as_of"] == instant
    assert _identities(over_http) == _identities(over_mcp)


BATCH = ["credential rotation", "hybrid retrieval fusion", "vault sidecar token"]


def test_a_batch_answers_identically_on_both_surfaces(region: dict[str, Any]) -> None:
    over_http = _http(region, "post", "/search/batch", json={"queries": BATCH, "max_results": 3})
    over_mcp = region["tools"].search_context_batch(region["kb"], BATCH, "hybrid", 3)

    assert _identities(over_http) == _identities(over_mcp)
    assert over_http["counts"] == over_mcp["counts"]
    assert [_identities(each) for each in over_http["searches"]] == [
        _identities(each) for each in over_mcp["searches"]
    ]
    assert over_http.get("graph_generation") == over_mcp.get("graph_generation")


def test_each_query_in_a_batch_answers_as_it_would_alone(region: dict[str, Any]) -> None:
    batch = region["tools"].search_context_batch(region["kb"], BATCH, "hybrid", 3)

    for query, answered in zip(BATCH, batch["searches"], strict=True):
        alone = region["tools"].search_context(region["kb"], query, "hybrid", 3)
        assert answered["query"] == query
        assert _identities(answered) == _identities(alone)
        assert answered["lineage"]["query_id"] == alone["lineage"]["query_id"]


def test_the_merged_context_is_deduplicated_and_ordered_by_rank(region: dict[str, Any]) -> None:
    batch = region["tools"].search_context_batch(region["kb"], BATCH, "hybrid", 3)
    merged = _identities(batch)
    per_query = [_identities(each) for each in batch["searches"]]

    assert len(merged) == len(set(merged)), "a passage appears once in the merged context"
    assert set(merged) == {hit for hits in per_query for hit in hits}, "and nothing is lost"
    assert batch["counts"]["overlap"] > 0, "the fixture must overlap, or dedup is untested"
    assert batch["counts"]["overlap"] == batch["counts"]["hits"] - len(merged)

    ranks = [hit["batch"]["best_rank"] for hit in batch["results"]]
    assert ranks == sorted(ranks)
    firsts = {hits[0] for hits in per_query if hits}
    assert set(merged[: len(firsts)]) == firsts

    for hit, identity in zip(batch["results"], merged, strict=True):
        found_by = hit["batch"]["matched_queries"]
        assert found_by == sorted(found_by)
        assert all(identity in per_query[index] for index in found_by)
        assert (
            min(per_query[index].index(identity) for index in found_by) + 1
            == (hit["batch"]["best_rank"])
        )


def test_a_repeated_query_is_asked_once_and_answered_twice(region: dict[str, Any]) -> None:
    batch = region["tools"].search_context_batch(
        region["kb"], ["rotation", "vault", "rotation"], "hybrid", 3
    )

    assert batch["counts"]["queries"] == 3
    assert batch["counts"]["distinct_queries"] == 2
    assert _identities(batch["searches"][0]) == _identities(batch["searches"][2])
    first = _identities(batch["searches"][0])[0]
    merged = dict(zip(_identities(batch), batch["results"], strict=True))
    assert {0, 2} <= set(merged[first]["batch"]["matched_queries"])


def test_per_query_false_returns_only_the_merged_context(region: dict[str, Any]) -> None:
    lean = _http(
        region,
        "post",
        "/search/batch",
        json={"queries": BATCH, "max_results": 3, "per_query": False},
    )
    full = _http(region, "post", "/search/batch", json={"queries": BATCH, "max_results": 3})

    assert "searches" not in lean
    assert _identities(lean) == _identities(full)


def test_batch_criteria_apply_to_every_query(region: dict[str, Any]) -> None:
    body = {"queries": BATCH, "max_results": 3, "node_types": ["chunk"]}
    over_http = _http(region, "post", "/search/batch", json=body)
    over_mcp = region["tools"].search_context_batch(
        region["kb"], BATCH, "hybrid", 3, node_types=["chunk"]
    )

    assert _identities(over_http) == _identities(over_mcp)
    assert over_mcp["criteria"]["node_types"] == ["chunk"]
    assert over_http["criteria"] == over_mcp["criteria"]
    for query, each in zip(BATCH, over_mcp["searches"], strict=True):
        alone = region["tools"].search_context(
            region["kb"], query, "hybrid", 3, node_types=["chunk"]
        )
        assert _identities(each) == _identities(alone)


def test_a_pinned_batch_verifies_its_snapshot_once(
    region: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.services import snapshots

    snapshot_id = region["tools"].seal_snapshot(region["kb"], label="batch")["snapshot_id"]
    verified: list[str] = []
    original = snapshots.require_current

    def counting(context: Any, requested: str) -> Any:
        verified.append(requested)
        return original(context, requested)

    monkeypatch.setattr(snapshots, "require_current", counting)
    batch = region["tools"].search_context_batch(
        region["kb"], BATCH, "hybrid", 3, snapshot_id=snapshot_id
    )

    assert verified == [snapshot_id]
    for each in batch["searches"]:
        assert each["lineage"]["state"]["snapshot_id"] == snapshot_id


@pytest.mark.parametrize(
    ("queries", "max_results", "fragment"),
    [
        ([], 10, "non-empty list"),
        (["rotation", "   "], 10, "queries[1] is empty"),
        (["rotation"] * 26, 10, "at most 25 queries"),
        (["rotation"] * 20, 60, "at most 1000 hits"),
    ],
)
def test_a_malformed_batch_is_refused_with_one_text(
    region: dict[str, Any], queries: list[str], max_results: int, fragment: str
) -> None:
    response = region["client"].post(
        "/search/batch", json={"queries": queries, "max_results": max_results}
    )
    with pytest.raises(ServiceError) as refused:
        region["tools"].search_context_batch(region["kb"], queries, "hybrid", max_results)

    assert response.status_code == 422
    assert response.json()["detail"] == str(refused.value)
    assert response.json()["code"] == refused.value.code == "INVALID_REQUEST"
    assert fragment in str(refused.value)


def test_relevant_files_answers_identically(region: dict[str, Any]) -> None:
    over_http = _http(
        region, "post", "/relevant-files", json={"query": "credential rotation", "max_results": 5}
    )
    over_mcp = region["tools"].get_relevant_files(region["kb"], "credential rotation", max_files=5)

    http_paths = [item.get("relative_path") for item in over_http["files"]]
    mcp_paths = [item.get("relative_path") for item in over_mcp["files"]]
    assert http_paths == mcp_paths
    assert len(http_paths) == len(set(http_paths))


def _a_node(region: dict[str, Any]) -> str:
    payload = _http(region, "post", "/search", json={"query": "rotation", "max_results": 5})
    for item in payload["results"]:
        node_id = item.get("node_id")
        if node_id:
            return str(node_id)
    pytest.skip("no node id in the corpus to walk from")


def test_graph_neighbors_walk_identically(region: dict[str, Any]) -> None:
    node_id = _a_node(region)
    over_http = _http(region, "get", "/graph/neighbors", params={"node_id": node_id, "depth": 2})
    over_mcp = region["tools"].get_graph_neighbors(region["kb"], node_id, 2)

    assert [item["node_id"] for item in over_http["neighbors"]] == [
        item["node_id"] for item in over_mcp["neighbors"]
    ]
    assert over_http["depth"] == over_mcp["depth"]


def test_graph_slice_answers_identically(region: dict[str, Any]) -> None:
    node_id = _a_node(region)
    over_http = _http(
        region, "get", "/graph/slice", params={"node_id": node_id, "depth": 2, "limit": 10}
    )
    over_mcp = region["tools"].get_graph_slice(region["kb"], node_id, 2, limit=10)

    assert [node.get("id") for node in over_http["nodes"]] == [
        node.get("id") for node in over_mcp["nodes"]
    ]
    assert over_http["depths"] == over_mcp["depths"]
    assert over_http["truncated"] == over_mcp["truncated"]


def test_explain_node_answers_identically(region: dict[str, Any]) -> None:
    node_id = _a_node(region)
    over_http = _http(region, "get", "/nodes/explain", params={"node_id": node_id})
    over_mcp = region["tools"].explain_node(region["kb"], node_id)
    assert over_http == over_mcp


def test_file_summary_answers_identically(region: dict[str, Any]) -> None:
    over_http = _http(region, "get", "/files/summary", params={"path": "guide/deploy.md"})
    over_mcp = region["tools"].get_file_summary(region["kb"], "guide/deploy.md")
    assert over_http == over_mcp
    assert over_mcp.get("content"), "the shared implementation returns the file's text"


def test_repo_map_answers_identically(region: dict[str, Any]) -> None:
    over_http = _http(region, "get", "/sources/docs/repo-map")
    over_mcp = region["tools"].get_repo_map(region["kb"], "docs")
    assert over_http == over_mcp


def test_an_unknown_knowledge_base_is_refused_with_one_text(region: dict[str, Any]) -> None:
    response = region["client"].post(
        "/search", json={"query": "rotation", "knowledge_base": "somewhere-else"}
    )
    assert response.status_code == 404

    with pytest.raises(ServiceError) as refused:
        region["tools"].search_context("somewhere-else", "rotation")

    assert response.json()["detail"] == str(refused.value)
    assert "somewhere-else" in str(refused.value)


def test_the_refusal_is_a_value_error_so_the_sdk_boundary_still_reads_it(
    region: dict[str, Any],
) -> None:
    with pytest.raises(ValueError):
        region["tools"].search_context("somewhere-else", "rotation")


def test_the_overview_answers_identically_on_both_surfaces(region: dict[str, Any]) -> None:
    over_http = _http(region, "get", "/knowledge-base/overview")
    over_mcp = region["tools"].describe_knowledge_base(region["kb"])

    assert over_http == over_mcp
    assert over_mcp["totals"]["documents"] == len(CORPUS)
    assert [s["name"] for s in over_mcp["sources"]] == ["docs"]


@pytest.mark.parametrize(
    ("params", "kwargs"),
    [
        ({}, {}),
        ({"path_contains": "GUIDE/"}, {"path_contains": "GUIDE/"}),
        (
            {"extension": ["MD"], "limit": 2, "offset": 1},
            {"extensions": ["MD"], "limit": 2, "offset": 1},
        ),
        ({"order": "recent", "source_name": "docs"}, {"order": "recent", "source_name": "docs"}),
    ],
)
def test_documents_list_identically_on_both_surfaces(
    region: dict[str, Any], params: dict[str, Any], kwargs: dict[str, Any]
) -> None:
    over_http = _http(region, "get", "/documents", params=params)
    over_mcp = region["tools"].list_documents(region["kb"], **kwargs)

    assert over_http == over_mcp


@pytest.mark.parametrize(
    ("params", "kwargs", "status"),
    [
        ({"source_name": "nowhere"}, {"source_name": "nowhere"}, 404),
        ({"order": "random"}, {"order": "random"}, 422),
        ({"extension": ["p*f"]}, {"extensions": ["p*f"]}, 422),
    ],
)
def test_documents_refuse_with_one_text(
    region: dict[str, Any], params: dict[str, Any], kwargs: dict[str, Any], status: int
) -> None:
    response = region["client"].get("/documents", params=params)
    with pytest.raises(ServiceError) as refused:
        region["tools"].list_documents(region["kb"], **kwargs)

    assert response.status_code == status
    assert response.json()["detail"] == str(refused.value)


def test_a_source_is_described_identically_on_both_surfaces(region: dict[str, Any]) -> None:
    over_http = _http(region, "get", "/sources/docs/overview")
    over_mcp = region["tools"].describe_source(region["kb"], "docs")

    assert over_http == over_mcp
    assert over_mcp["totals"]["documents"] == len(CORPUS)
    assert {row["directory"] for row in over_mcp["by_directory"]} == {"guide/", "notes/"}


@pytest.mark.parametrize("path", ["guide/deploy.md", "DEPLOY.md", "docs/notes/rotation.md", ".md"])
def test_a_document_is_described_identically_on_both_surfaces(
    region: dict[str, Any], path: str
) -> None:
    over_http = _http(region, "get", "/documents/detail", params={"path": path})
    over_mcp = region["tools"].describe_document(region["kb"], path)

    assert over_http == over_mcp
    if path == ".md":
        assert over_mcp["document"] is None and over_mcp["total_candidates"] == len(CORPUS)
    else:
        assert over_mcp["document"]["source"] == "docs"


@pytest.mark.parametrize(
    ("params", "kwargs"),
    [
        ({}, {}),
        (
            {"source_name": "docs", "cross_source_only": True},
            {"source_name": "docs", "cross_source_only": True},
        ),
        ({"edge_type": ["references"], "limit": 1}, {"edge_types": ["references"], "limit": 1}),
        (
            {"document": "deploy.md", "direction": "in"},
            {"document": "deploy.md", "direction": "in"},
        ),
    ],
)
def test_document_links_list_identically_on_both_surfaces(
    region: dict[str, Any], params: dict[str, Any], kwargs: dict[str, Any]
) -> None:
    over_http = _http(region, "get", "/documents/links", params=params)
    over_mcp = region["tools"].list_document_links(region["kb"], **kwargs)

    assert over_http == over_mcp


@pytest.mark.parametrize(
    ("path", "params", "call", "status"),
    [
        ("/sources/nowhere/overview", {}, ("describe_source", ("nowhere",), {}), 404),
        (
            "/documents/detail",
            {"path": "missing.md"},
            ("describe_document", ("missing.md",), {}),
            404,
        ),
        (
            "/documents/links",
            {"other_source": "docs"},
            ("list_document_links", (), {"other_source": "docs"}),
            422,
        ),
        (
            "/documents/links",
            {"direction": "in"},
            ("list_document_links", (), {"direction": "in"}),
            422,
        ),
        (
            "/documents/links",
            {"document": "missing.md"},
            ("list_document_links", (), {"document": "missing.md"}),
            404,
        ),
    ],
)
def test_details_refuse_with_one_text(
    region: dict[str, Any], path: str, params: dict[str, Any], call: tuple, status: int
) -> None:
    response = region["client"].get(path, params=params)
    name, args, kwargs = call
    with pytest.raises(ServiceError) as refused:
        getattr(region["tools"], name)(region["kb"], *args, **kwargs)

    assert response.status_code == status
    assert response.json()["detail"] == str(refused.value)


CONFORMED = {
    "search": ("POST /search", "search_context"),
    "search_batch": ("POST /search/batch", "search_context_batch"),
    "relevant_files": ("POST /relevant-files", "get_relevant_files"),
    "neighbors": ("GET /graph/neighbors", "get_graph_neighbors"),
    "slice_": ("GET /graph/slice", "get_graph_slice"),
    "explain_node": ("GET /nodes/explain", "explain_node"),
    "file_summary": ("GET /files/summary", "get_file_summary"),
    "repo_map": ("GET /sources/{id}/repo-map", "get_repo_map"),
    "answer": ("POST /assistant/chat", "ask_knowledge_base"),
    "visualize": ("POST /assistant/visual", "create_visual"),
    "assess_evidence": ("POST /assistant/assess", "assess_evidence"),
    "get_media": ("GET /media", "get_image"),
    "queue_status": ("GET /queue", "get_index_queue"),
    "overview": ("GET /knowledge-base/overview", "describe_knowledge_base"),
    "documents": ("GET /documents", "list_documents"),
    "source": ("GET /sources/{name}/overview", "describe_source"),
    "document": ("GET /documents/detail", "describe_document"),
    "entity": ("GET /entities", "get_entity"),
    "links": ("GET /documents/links", "list_document_links"),
    "browse": ("GET /documents/tree", "browse_source"),
    "read_document": ("GET /documents/content", "read_document"),
    "export_source": ("GET /sources/{name}/export", "export_source"),
    "archive_documents": ("POST /documents/archive", "archive_documents"),
    "reinstate_documents": ("POST /documents/reinstate", "reinstate_documents"),
    "archived_documents": ("GET /documents/archived", "list_archived_documents"),
    "cancel_sync": ("POST /sources/{name}/cancel", "cancel_sync"),
    "wait_for_visible": ("GET /visibility/wait", "wait_for_visible"),
    "list_activity": ("GET /activity", "list_activity"),
    "indexing_timings": ("GET /indexing/timings", "get_indexing_timings"),
}


def test_every_extracted_operation_is_in_the_matrix() -> None:
    import inspect

    from pheasant.services import activity as activity_service
    from pheasant.services import archive as archive_service
    from pheasant.services import assistant as assistant_service
    from pheasant.services import graph as graph_service
    from pheasant.services import index_queue as index_queue_service
    from pheasant.services import indexing_timings as indexing_timings_service
    from pheasant.services import inventory as inventory_service
    from pheasant.services import inventory_detail as inventory_detail_service
    from pheasant.services import media as media_service
    from pheasant.services import retrieval as retrieval_service
    from pheasant.services import source_browser as source_browser_service
    from pheasant.services import source_export as source_export_service
    from pheasant.services import sync_control as sync_control_service
    from pheasant.services import voice as voice_service
    from pheasant.services import web_pages as web_pages_service

    public: set[str] = set()
    for module in (
        retrieval_service,
        graph_service,
        assistant_service,
        media_service,
        index_queue_service,
        indexing_timings_service,
        inventory_service,
        inventory_detail_service,
        source_browser_service,
        source_export_service,
        web_pages_service,
        archive_service,
        sync_control_service,
        voice_service,
        activity_service,
    ):
        for name, value in vars(module).items():
            if name.startswith("_") or not inspect.isfunction(value):
                continue
            if value.__module__ != module.__name__:
                continue
            public.add(name)
    public.discard("require_readable")
    public.discard("compose")
    public.discard("version")
    public.discard("ordered")
    public.discard("from_extension")
    public.discard("clear_extension_activity")
    public.discard("memory_enabled")
    public.discard("freshness")
    public.discard("visible_at")
    public.discard("admit")
    public.discard("render_visual")
    public.discard("acquire")
    public.discard("create_request_budget")
    public.discard("parse_expansion")
    public.discard("neighbor_filter")
    public.discard("normalize_extensions")
    public.discard("extension_of")
    public.discard("document_row")
    public.discard("reader")
    public.discard("raw_document")
    public.discard("original_path")
    public.discard("resolve_document")
    public.discard("page_snapshot")
    public.discard("snapshot_path")
    public.discard("export_source_file")
    public.discard("parquet_of")
    public.discard("classify")
    public.discard("clean_directory")
    public.discard("guard_masked")
    public.discard("voice_status")
    public.discard("start_voice_session")
    public.discard("websocket_url")
    public.discard("session_request_body")
    public.discard("open_relay")
    public.discard("relay_ticket")
    public.discard("transport")

    missing = sorted(public - set(CONFORMED))
    assert not missing, (
        f"these service operations have no conformance case: {missing}. Add one, or — if the "
        "operation genuinely exists on one surface only — say so here, because an operation "
        "with one caller today is one that grows a second implementation tomorrow."
    )


def test_the_tools_facade_still_exposes_every_conformed_operation() -> None:
    for _operation, (_route, tool) in CONFORMED.items():
        assert hasattr(PheasantTools, tool), f"the MCP surface lost {tool}"


def _drifted_sections(message: str, prefix: str) -> list[str]:
    body = message.split("region: ", 1)[-1].split(" changed since", 1)[0]
    return sorted(part.strip() for part in body.split(",") if part.strip().startswith(prefix))


def _identities(payload: dict[str, Any]) -> list[str]:
    return [
        str(item.get("chunk_id") or item.get("node_id") or "")
        for item in payload.get("results") or []
    ]


def test_the_corpus_is_real_enough_to_prove_something(region: dict[str, Any]) -> None:
    payload = _http(region, "post", "/search", json={"query": "credential rotation"})
    assert payload["results"], "the fixture corpus answers nothing — the matrix proves nothing"
    assert Path(region["config"].pheasant.workspace_root).exists()


def _kept_artifacts(region: dict[str, Any]) -> None:
    from pheasant.services import artifacts as artifact_service

    if region.get("kept"):
        return
    for title in ("Quarterly Roadmap", "Vault_rotation 100% notes"):
        artifact_service.save(
            region["tools"].services,
            artifact_service.SaveRequest(title=title, markdown="body", principal="ada@example.com"),
        )
    region["kept"] = True


@pytest.mark.parametrize("q", ["roadmap", "road*map", "r?admap", "100%", "vault_", "nothing-here"])
def test_artifacts_search_identically_on_both_surfaces(region: dict[str, Any], q: str) -> None:
    _kept_artifacts(region)
    over_http = _http(region, "get", "/artifacts", params={"q": q})
    over_mcp = region["tools"].list_artifacts(region["kb"], q=q)

    def settled(payload: dict[str, Any]) -> dict[str, Any]:
        rows = [
            {k: v for k, v in row.items() if k != "index_status"} for row in payload["artifacts"]
        ]
        return {**payload, "artifacts": rows}

    assert settled(over_http) == settled(over_mcp)


def test_an_overlong_artifact_query_is_refused_with_one_text(region: dict[str, Any]) -> None:
    response = region["client"].get("/artifacts", params={"q": "x" * 201})
    with pytest.raises(ServiceError) as refused:
        region["tools"].list_artifacts(region["kb"], q="x" * 201)

    assert response.status_code == 422
    assert response.json()["detail"] == str(refused.value)


def test_hit_annotations_reach_both_surfaces_alike(region: dict[str, Any], monkeypatch) -> None:
    from pheasant.services import retrieval

    def mark(context: Any, hits: list[dict[str, Any]]) -> None:
        for hit in hits:
            hit["origin"] = "capture"
            hit["highlight"] = {"seq": 0, "exact": "rotation", "note": "", "anchored": "exact"}

    monkeypatch.setattr(retrieval, "annotate_hits", mark)
    body = {"query": "credential rotation", "mode": "hybrid", "max_results": 5}
    over_http = _http(region, "post", "/search", json=body)
    over_mcp = region["tools"].search_context(region["kb"], "credential rotation", "hybrid", 5)
    assert over_http["results"]
    for payload in (over_http, over_mcp):
        assert all(
            h["origin"] == "capture" and h["highlight"]["seq"] == 0 for h in payload["results"]
        )
