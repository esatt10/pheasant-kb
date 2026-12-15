"""The same operation, through both surfaces, against one corpus.

pheasant has two public APIs. The documentation said they were one facade
exposed twice; they were two implementations, and by the time this test was
written **six** operations had diverged in ways nobody decided:

===========================  ==========================================
``relevant_files``           deduplicated by path over HTTP only
``relevant_files``           honoured the memory policy over HTTP only —
                             so an agent could be served a record the
                             region *knew* was corrected
``relevant_files``           honoured ``section`` over HTTP only
``graph_neighbors``          hierarchy-first, ``max_nodes`` and the two
                             exclusions existed over HTTP only, so the
                             same node returned a different ordering
``explain_node``             returned the node's attributes over HTTP only
``file_summary``             chunk-ordered summary, the file's content and
                             **the ACL check** existed over HTTP only
``search``                   recorded its metrics over HTTP only, so every
                             agent's search was invisible to the counters
                             an operator sizes the region with
===========================  ==========================================

Each is one line that landed on the surface whose bug report arrived. None is
a thing a reviewer could have seen, because seeing it means reading two files
five hundred lines apart and noticing an absence.

So this is a matrix rather than a set of assertions: every operation that
exists on both surfaces is driven through both against one indexed corpus, and
the answers must match. A new operation added to one surface and forgotten on
the other fails here; so does a fix applied to one copy of something.

**Refusal text is part of it.** An agent told only that something failed will
retry the same call; "Unknown source: notes" is what it can act on. Two
spellings of one refusal is the same defect as two implementations of one
operation, one level down.
"""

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
    """One indexed corpus, one HTTP client, one tool facade.

    Module-scoped: indexing twice would be slower and would prove less — the
    point is that the *same* state answers both surfaces.
    """

    return _build_region(tmp_path_factory.mktemp("conformance"))


@pytest.fixture
def disposable_region(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """A region a test may move.

    Every other test here reads; the shared module-scoped region is what makes
    "the same state answers both surfaces" true. A test that has to *drift*
    the corpus to prove a refusal cannot use it, and must not quietly leave
    the next test a different corpus.
    """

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
    # Serve the *published* graph on both surfaces, which is what the
    # generation id on each response says they are serving.
    #
    # Not a workaround for a divergence between the two implementations —
    # there is one implementation now. It equalises an input. A graph built
    # in memory during a sync and the same graph loaded back from disk hold
    # identical nodes and edges in a different insertion order, so
    # `search_graph` enumerates equal-scoring nodes in a different order and
    # the fusion's tie-break carries that into the tail of the results. The
    # process that indexed has the first; a process that started afterwards
    # has the second. Comparing them without this compares two graph
    # *orderings*, not two operations.
    #
    # The underlying tie-order sensitivity is real, pre-existing and worth its
    # own change: a deterministic tie-break inside the graph arm is a ranking
    # change and needs its own evidence, not a line in a refactor.
    tools.engine.reload_graph()
    client = TestClient(create_app(config, config_path=str(root / "pheasant.yaml")))

    return {"config": config, "tools": tools, "client": client, "kb": config.knowledge_base_id}


def _http(region: dict[str, Any], method: str, path: str, **kwargs: Any) -> Any:
    response = getattr(region["client"], method)(path, **kwargs)
    assert response.status_code == 200, f"{path} -> {response.status_code}: {response.text}"
    return response.json()


# ---------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    ["credential rotation", "hybrid retrieval fusion", "vault sidecar token"],
)
def test_search_answers_identically_on_both_surfaces(region: dict[str, Any], query: str) -> None:
    """The highest-traffic operation, and the one that already diverged."""

    over_http = _http(
        region, "post", "/search", json={"query": query, "mode": "hybrid", "max_results": 5}
    )
    over_mcp = region["tools"].search_context(region["kb"], query, "hybrid", 5)

    assert _identities(over_http) == _identities(over_mcp)
    assert over_http["counts"] == over_mcp["counts"]
    assert over_http.get("graph_generation") == over_mcp.get("graph_generation")


def test_search_criteria_apply_identically(region: dict[str, Any]) -> None:
    """Criteria are the filters both surfaces used to apply for themselves,
    each with its own over-fetch."""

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
    """The seventh divergence, and the one `seal_snapshot` had already promised.

    ``services.retrieval.SearchRequest`` has carried ``snapshot_id`` since the
    readiness plane shipped, and ``/search`` passed it. ``search_context`` did
    not accept it — while ``seal_snapshot``'s own tool description told agents
    to "pin a search to the returned snapshot_id". An MCP agent could seal a
    snapshot and could not use it, which is the shape this file exists for:
    one line that landed on the surface whose caller asked first.
    """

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
    """And the refusal is the same refusal, with the same text.

    A pinned search is answered from that state or it is not answered. An
    agent told only that something failed will retry the same call; the
    sections that moved are what it can act on.
    """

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

    # The *code* is the machine-readable half and must be the same on both
    # surfaces; the message is what a reader acts on and must name the
    # sections that moved. MCP carries a string and nothing else, so an agent
    # maps the text onto the code the readiness contract publishes.
    assert response.status_code >= 400
    assert over_mcp.value.code == "SNAPSHOT_DRIFTED"
    assert over_mcp.value.retryable is False
    assert "corpus" in str(over_mcp.value), "the refusal names the section that moved"

    body = response.json()
    assert body["code"] == over_mcp.value.code
    assert body["retryable"] is over_mcp.value.retryable

    # The corpus sections are compared rather than the whole message. Both
    # surfaces read one `/state`, but each holds its own engine, and only the
    # one this test reloaded has the new graph — so the HTTP refusal names
    # fewer `graph.*` sections. That is the same graph-reload timing the
    # fixture equalises for the read paths, not a second refusal: what must
    # match is the code, the retryability, and what the drift *was*.
    assert _drifted_sections(body["detail"], "corpus.") == _drifted_sections(
        str(over_mcp.value), "corpus."
    ), "one refusal, naming one drift"


def test_as_of_reaches_the_lineage_from_both_surfaces(region: dict[str, Any]) -> None:
    """`as_of` is echoed even where the region holds no memory.

    Which is exactly where a caller most needs to be told it did nothing —
    and, until now, the surface that could not say it was the one agents use.
    """

    instant = "2020-01-01T00:00:00Z"
    over_http = _http(
        region, "post", "/search", json={"query": "rotation", "max_results": 3, "as_of": instant}
    )
    over_mcp = region["tools"].search_context(region["kb"], "rotation", "hybrid", 3, as_of=instant)

    assert over_http["lineage"]["state"]["as_of"] == instant
    assert over_mcp["lineage"]["state"]["as_of"] == instant
    assert _identities(over_http) == _identities(over_mcp)


# ---------------------------------------------------------------------------
# Bulk retrieval
# ---------------------------------------------------------------------------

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
    """Batching changes the round trips, never the answer to any one query."""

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

    # Rank-major: every query's best hit leads, so truncation keeps coverage.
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
    """Re-deriving the manifest is the costly part of a pinned search; a batch
    of N pays it once, and every query still reports the pin in its lineage."""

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
    """Three of the six divergences were in this one operation."""

    over_http = _http(
        region, "post", "/relevant-files", json={"query": "credential rotation", "max_results": 5}
    )
    over_mcp = region["tools"].get_relevant_files(region["kb"], "credential rotation", max_files=5)

    http_paths = [item.get("relative_path") for item in over_http["files"]]
    mcp_paths = [item.get("relative_path") for item in over_mcp["files"]]
    assert http_paths == mcp_paths
    # …and the deduplication both surfaces now share.
    assert len(http_paths) == len(set(http_paths))


# ---------------------------------------------------------------------------
# Graph reads
# ---------------------------------------------------------------------------


def _a_node(region: dict[str, Any]) -> str:
    payload = _http(region, "post", "/search", json={"query": "rotation", "max_results": 5})
    for item in payload["results"]:
        node_id = item.get("node_id")
        if node_id:
            return str(node_id)
    pytest.skip("no node id in the corpus to walk from")


def test_graph_neighbors_walk_identically(region: dict[str, Any]) -> None:
    """Two BFS implementations, one of which walked hierarchy edges first."""

    node_id = _a_node(region)
    over_http = _http(region, "get", "/graph/neighbors", params={"node_id": node_id, "depth": 2})
    over_mcp = region["tools"].get_graph_neighbors(region["kb"], node_id, 2)

    assert [item["node_id"] for item in over_http["neighbors"]] == [
        item["node_id"] for item in over_mcp["neighbors"]
    ]
    assert over_http["depth"] == over_mcp["depth"]


def test_graph_slice_answers_identically(region: dict[str, Any]) -> None:
    """The MCP copy reported no `depths` and no `truncated` at all."""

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
    """The MCP copy omitted the node's attributes."""

    node_id = _a_node(region)
    over_http = _http(region, "get", "/nodes/explain", params={"node_id": node_id})
    over_mcp = region["tools"].explain_node(region["kb"], node_id)
    assert over_http == over_mcp


def test_file_summary_answers_identically(region: dict[str, Any]) -> None:
    """The MCP copy concatenated in join order and returned no content."""

    over_http = _http(region, "get", "/files/summary", params={"path": "guide/deploy.md"})
    over_mcp = region["tools"].get_file_summary(region["kb"], "guide/deploy.md")
    assert over_http == over_mcp
    assert over_mcp.get("content"), "the shared implementation returns the file's text"


def test_repo_map_answers_identically(region: dict[str, Any]) -> None:
    over_http = _http(region, "get", "/sources/docs/repo-map")
    over_mcp = region["tools"].get_repo_map(region["kb"], "docs")
    assert over_http == over_mcp


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


def test_an_unknown_knowledge_base_is_refused_with_one_text(region: dict[str, Any]) -> None:
    """HTTP used to search the configured region anyway; MCP raised.

    Now both refuse, and both say the same thing — which is what an agent
    needs, since it is the text and not the status that tells it what to fix.
    """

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
    """`mcp_server/server.py` translates ValueError/KeyError into an
    informative `ToolError`. A refusal type outside that set would have blanked
    the reason on every tool at once — which is a defect this repository has
    already shipped once, when an SDK upgrade did exactly that."""

    with pytest.raises(ValueError):
        region["tools"].search_context("somewhere-else", "rotation")


# ---------------------------------------------------------------------------
# Inventory: what the knowledge base holds
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# The matrix stays complete
# ---------------------------------------------------------------------------


#: Operations extracted into `pheasant.services`, with the surfaces that call
#: them. Adding an operation to the layer without adding it here fails below.
CONFORMED = {
    "search": ("POST /search", "search_context"),
    "search_batch": ("POST /search/batch", "search_context_batch"),
    "relevant_files": ("POST /relevant-files", "get_relevant_files"),
    "neighbors": ("GET /graph/neighbors", "get_graph_neighbors"),
    "slice_": ("GET /graph/slice", "get_graph_slice"),
    "explain_node": ("GET /nodes/explain", "explain_node"),
    "file_summary": ("GET /files/summary", "get_file_summary"),
    "repo_map": ("GET /sources/{id}/repo-map", "get_repo_map"),
    # Driven in tests/test_image_references.py, test_grounded_visuals.py and
    # test_conversation.py, over corpora that hold images and turns.
    "answer": ("POST /assistant/chat", "ask_knowledge_base"),
    "visualize": ("POST /assistant/visual", "create_visual"),
    # Driven through both surfaces in tests/test_decisions_api.py, refusal text
    # included: it needs a fake Decisions API wire, which this corpus does not.
    "assess_evidence": ("POST /assistant/assess", "assess_evidence"),
    "get_media": ("GET /media", "get_image"),
    # Driven through both surfaces in tests/test_index_queue_status.py, refusal
    # text included: its fixture needs a queue-enabled region this one is not.
    "queue_status": ("GET /queue", "get_index_queue"),
    "overview": ("GET /knowledge-base/overview", "describe_knowledge_base"),
    "documents": ("GET /documents", "list_documents"),
    "source": ("GET /sources/{name}/overview", "describe_source"),
    "document": ("GET /documents/detail", "describe_document"),
    # Driven through both surfaces in tests/test_entity_registry.py, refusal
    # text included: its corpus is built with entity extraction and an ACL.
    "entity": ("GET /entities", "get_entity"),
    "links": ("GET /documents/links", "list_document_links"),
    # Driven through both surfaces in tests/test_source_browser.py, refusal
    # text included: its corpus holds the folders, images and overlapping
    # chunks the two operations exist for.
    "browse": ("GET /documents/tree", "browse_source"),
    "read_document": ("GET /documents/content", "read_document"),
    # Driven through both surfaces in tests/test_source_export.py, refusal text
    # included, over a corpus with a binary original to carry.
    "export_source": ("GET /sources/{name}/export", "export_source"),
    # Driven through both surfaces in tests/test_document_archive.py, refusal
    # text included: removing a document needs a corpus of its own to remove.
    "archive_documents": ("POST /documents/archive", "archive_documents"),
    "reinstate_documents": ("POST /documents/reinstate", "reinstate_documents"),
    "archived_documents": ("GET /documents/archived", "list_archived_documents"),
    # Driven through both surfaces in tests/test_sync_cancellation.py, refusal
    # text included: a cancel needs a sync running to accept it.
    "cancel_sync": ("POST /sources/{name}/cancel", "cancel_sync"),
    # Driven through both surfaces in tests/test_visibility.py, refusal text
    # included: a token needs a sync to have numbered it.
    "wait_for_visible": ("GET /visibility/wait", "wait_for_visible"),
    # Driven through both surfaces in tests/test_activity.py, refusal text
    # included, over a queue-enabled region with tasks waiting.
    "list_activity": ("GET /activity", "list_activity"),
    # Driven through both surfaces in tests/test_indexing_timings.py, refusal
    # text included, over a region whose syncs recorded timings.
    "indexing_timings": ("GET /indexing/timings", "get_indexing_timings"),
}


def test_every_extracted_operation_is_in_the_matrix() -> None:
    """A service function with no conformance case is an operation whose two
    callers are free to drift again — which is the whole thing this package
    exists to stop."""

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
    # Predicates called *by* the operations rather than operations themselves,
    # and neither surface exposes either as one. They are public because a
    # second caller legitimately shares them — `memory_enabled` answers the one
    # question `describe_retrieval`, the memory routes and the readiness probes
    # all have to agree on, and a private copy per caller is how a region ends
    # up reporting memory off while it is on.
    public.discard("require_readable")
    # `list_activity`'s own pieces: `compose` joins jobs and queue tasks into
    # items, `from_extension` shapes an extension's, `ordered` sorts them and
    # `version` fingerprints them. Public so the event stream and the
    # tests can use them; neither surface offers either as an operation.
    public.discard("compose")
    public.discard("version")
    public.discard("ordered")
    public.discard("from_extension")
    # Clearing finished extension entries changes the caller's Activity
    # display, not the run, audit trail or deliverable. HTTP UI only;
    # tests/test_harness_activity.py exercises the endpoint and isolation.
    public.discard("clear_extension_activity")
    public.discard("memory_enabled")
    # The answer's freshness label, computed inside `services.assistant.answer`
    # (both surfaces get it there); not an operation of its own.
    public.discard("freshness")
    # `admit` is `answer`'s own refusal, public so the streaming route can
    # refuse with a status code before it opens a stream. `render_visual`
    # exists on one transport on purpose: only a *stream* can send the answer
    # first and the picture after; MCP returns one result, built by `answer`.
    public.discard("admit")
    public.discard("render_visual")
    # `acquire` and `create_request_budget` are `answer`'s admission and
    # deadline, public for the same reason as `admit`: the HTTP routes take
    # them before dispatch so a stream refuses with a status code and its
    # deadline covers the work done before `answer` runs. MCP gets both inside
    # `answer`.
    public.discard("acquire")
    public.discard("create_request_budget")
    # `search`'s graph expansion: `parse_expansion` is its refusal and
    # `neighbor_filter` its ACL predicate, both called inside the operation and
    # neither exposed as one. Expansion itself is driven through both surfaces
    # in tests/test_search_expansion.py, refusal text included.
    public.discard("parse_expansion")
    public.discard("neighbor_filter")
    # `documents`' argument parsing and a path helper, called inside the
    # operations and by the assistant that renders their result.
    public.discard("normalize_extensions")
    public.discard("extension_of")
    # The listing's scope, row shape and ACL filter, shared with
    # `inventory_detail` so a document is listable on exactly the same terms
    # wherever it is described.
    public.discard("document_row")
    public.discard("reader")
    # `raw_document` exists on one transport on purpose: it serves a PDF's or
    # an image's bytes to a browser's own viewer, and an agent reads the same
    # document's text through `read_document`. `classify` and
    # `clean_directory` are the browser's helpers, called inside both
    # operations and by nothing that exposes them.
    public.discard("raw_document")
    # `page_snapshot` is `raw_document`'s twin for a fetched web page: the HTML
    # its text was extracted from, for a person's viewer to draw beside that
    # text. An agent reads the text itself through `read_document`.
    # `snapshot_path` is the predicate `read_document` reports `page` with.
    public.discard("page_snapshot")
    public.discard("snapshot_path")
    # `export_source_file` is `export_source` written to a file for HTTP's
    # `download=true`: one attachment for the whole selection. MCP carries the
    # file inside its result, so it pages with `export_source`, which is in the
    # matrix; both use one writer, and tests/test_source_export.py holds a
    # one-page source's download byte for byte equal to the MCP answer.
    public.discard("export_source_file")
    public.discard("classify")
    public.discard("clean_directory")
    # `guard_masked` is the predicate `read_document`, the raw viewer and the
    # page snapshot ask before serving an original file: whether the content
    # guard masked what was indexed, so only the masked text may be shown. A
    # helper inside operations that are in the matrix, not one of its own;
    # tests/test_content_guard.py drives it.
    public.discard("guard_masked")
    # Dictation exists on one transport on purpose: it mints a live
    # transcription session for a person's microphone, and an agent has no
    # microphone — it sends text through `ask_knowledge_base`. Driven over HTTP
    # in tests/test_voice_dictation.py and in a real browser in
    # tests/test_dictation_browser.py. `websocket_url` and
    # `session_request_body` are its helpers, called inside both operations.
    public.discard("voice_status")
    public.discard("start_voice_session")
    public.discard("websocket_url")
    public.discard("session_request_body")
    # The relay transport is the same operation's other half, and as HTTP-only:
    # `open_relay` redeems a ticket for the region's own dictation WebSocket,
    # `relay_ticket` reads it from the handshake, and `transport` is the rule
    # both operations choose by. Driven over real sockets in
    # tests/test_voice_relay.py and in the browser test's relayed case.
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
    """The sections a SNAPSHOT_DRIFTED refusal names, filtered by prefix."""

    body = message.split("region: ", 1)[-1].split(" changed since", 1)[0]
    return sorted(part.strip() for part in body.split(",") if part.strip().startswith(prefix))


def _identities(payload: dict[str, Any]) -> list[str]:
    return [
        str(item.get("chunk_id") or item.get("node_id") or "")
        for item in payload.get("results") or []
    ]


def test_the_corpus_is_real_enough_to_prove_something(region: dict[str, Any]) -> None:
    """A corpus where every query returns nothing would conform perfectly."""

    payload = _http(region, "post", "/search", json={"query": "credential rotation"})
    assert payload["results"], "the fixture corpus answers nothing — the matrix proves nothing"
    assert Path(region["config"].pheasant.workspace_root).exists()
