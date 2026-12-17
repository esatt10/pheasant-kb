"""Many knowledge bases on one region: created at runtime, scoped, switched, retired.

A pooled knowledge base (``services/knowledge_bases.py``) shares every process
and table of the region it lives on. What keeps it apart is scope
(``services/kb_scope.py``): a pooled knowledge base sees only its own sources,
and the configured one sees everything but the pooled ones'. These tests drive
that through each surface a person or an agent reaches it by:

* HTTP with the ``X-Pheasant-Knowledge-Base`` header (the web UI's switcher);
* HTTP under ``/k/<kb>/`` (a bookmark, a script);
* MCP's ``knowledge_base`` argument, and the two MCP tools that create and
  manage one;

and the lifecycle beat that archives an expired one and removes a retired one.

The property every region that never creates a pooled knowledge base relies
on is asserted first: with none, the scope adds nothing, so its searches and
listings run the statements they ran before.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import size_limit
from pheasant.search.criteria import source_of
from pheasant.services import kb_scope
from pheasant.services import knowledge_bases as kb_service
from pheasant.services.errors import (
    ConfiguredKnowledgeBase,
    KnowledgeBaseArchived,
    RemovalConfirmationRequired,
    ServiceError,
    SourceNotFound,
    UnknownKnowledgeBase,
)

pytestmark = pytest.mark.module_database

MAIN = {
    "guide/deploy.md": (
        "# Deployment guide\n\nThe gateway rotates credentials nightly. Restart the vault "
        "service after a rotation.\n"
    ),
    "guide/search.md": "# Search internals\n\nHybrid retrieval fuses three arms.\n",
}
LAUNCH = {
    "plan.md": (
        "# Launch plan\n\nThe zeppelin launch window opens on the ninth. The zeppelin "
        "crew rehearses the mooring drill twice.\n"
    ),
    "risks.md": "# Launch risks\n\nZeppelin mooring winds above forty knots delay the launch.\n",
}
HEADER = "X-Pheasant-Knowledge-Base"
KB = "q3-launch"
POOLED_SOURCE = f"{KB}~notes"


def _write(root: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.fixture(scope="module")
def region(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    root = tmp_path_factory.mktemp("pooled")
    workspace = root / "workspace"
    _write(workspace / "main", MAIN)
    _write(workspace / "launch", LAUNCH)
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "pooled",
                "state_path": str(root / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(root / "exports"),
                "defaults": "standalone",
            },
            "server": {"host": "127.0.0.1"},
            "storage": {"graph_snapshots": False},
            "sources": [
                {
                    "name": "docs",
                    "type": "markdown_folder",
                    "path": str(workspace / "main"),
                    "include": ["**/*.md"],
                }
            ],
        }
    )
    tools = PheasantTools(config)
    tools.engine.sync_source("docs", "full")
    tools.engine.reload_graph()
    kb_scope.invalidate()
    configured = config.knowledge_base_id
    before = {
        "scope": kb_scope.scope(tools.state, configured, configured, None, None, None),
        "clause": kb_scope.artifact_clause(tools.services, configured),
    }
    client = TestClient(create_app(config, config_path=root / "pheasant.yaml"))
    yield {
        "root": root,
        "workspace": workspace,
        "config": config,
        "tools": tools,
        "client": client,
        "configured": configured,
        "before": before,
    }
    # The scope's lookups are cached per process for a moment; leave none for
    # the next module's region.
    kb_scope.invalidate()


@pytest.fixture(scope="module")
def launched(region: dict[str, Any]) -> dict[str, Any]:
    """A short-lived knowledge base made over HTTP, with one source indexed into it."""

    client, tools = region["client"], region["tools"]
    response = client.post("/knowledge-bases", json={"name": "Q3 launch", "ttl_days": 14})
    assert response.status_code == 200, response.text
    registered = tools.register_source(
        KB,
        "notes",
        "markdown_folder",
        path=str(region["workspace"] / "launch"),
        include=["**/*.md"],
    )
    assert registered["source"]["name"] == POOLED_SOURCE
    assert registered["knowledge_base"] == KB
    tools.engine.sync_source(POOLED_SOURCE, "full")
    tools.engine.reload_graph()
    kb_scope.invalidate()
    return {"created": response.json()}


def _sources(payload: dict[str, Any]) -> set[str]:
    return {source_of(hit) for hit in payload["results"]} - {""}


def test_a_region_with_no_pooled_knowledge_base_scopes_nothing(region: dict[str, Any]) -> None:
    assert region["before"]["scope"] == (None, None, None)
    assert region["before"]["clause"] == ("", [])


def test_creating_one_over_http_lists_it_after_the_configured_one(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    created = launched["created"]
    assert created["id"] == KB
    assert created["name"] == "Q3 launch"
    assert created["kind"] == "short"
    assert created["lifecycle"] == "active"
    assert created["expires_at"]

    listed = region["client"].get("/knowledge-bases").json()
    ids = [entry["id"] for entry in listed["knowledge_bases"]]
    assert ids[0] == region["configured"]
    assert KB in ids
    assert listed["configured"] == region["configured"]

    described = region["client"].get(f"/knowledge-bases/{KB}").json()
    assert described["sources"] == [POOLED_SOURCE]
    assert described["documents"] == len(LAUNCH)

    over_mcp = region["tools"].list_knowledge_bases()
    assert [entry["id"] for entry in over_mcp["knowledge_bases"]] == ids


def test_a_second_knowledge_base_of_the_same_name_is_refused(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    response = region["client"].post("/knowledge-bases", json={"name": "q3-launch"})
    assert response.status_code == 409
    assert response.json()["code"] == "KNOWLEDGE_BASE_EXISTS"


def test_a_search_in_the_pooled_knowledge_base_sees_only_its_sources(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    client, tools = region["client"], region["tools"]
    question = {"query": "zeppelin mooring launch", "mode": "hybrid", "max_results": 10}

    by_header = client.post("/search", json=question, headers={HEADER: KB})
    assert by_header.status_code == 200, by_header.text
    assert by_header.json()["results"], "the pooled corpus answers nothing; the test proves nothing"
    assert _sources(by_header.json()) == {POOLED_SOURCE}

    by_prefix = client.post(f"/k/{KB}/search", json=question)
    assert by_prefix.status_code == 200, by_prefix.text
    assert _sources(by_prefix.json()) == {POOLED_SOURCE}

    over_mcp = tools.search_context(KB, question["query"], mode="hybrid", max_results=10)
    assert _sources(over_mcp) == {POOLED_SOURCE}


def test_the_configured_knowledge_base_no_longer_sees_the_pooled_sources(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    client, tools = region["client"], region["tools"]
    question = {"query": "zeppelin mooring launch", "mode": "hybrid", "max_results": 10}
    plain = client.post("/search", json=question).json()
    assert POOLED_SOURCE not in _sources(plain)
    assert POOLED_SOURCE not in _sources(
        tools.search_context(region["configured"], question["query"], max_results=10)
    )

    rotation = client.post("/search", json={"query": "gateway rotates credentials"}).json()
    assert _sources(rotation) == {"docs"}
    clause, params = kb_scope.artifact_clause(tools.services, region["configured"])
    assert clause and params == [region["configured"]]


def test_workspace_token_must_be_in_scope_and_published(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    from pheasant.services import visibility

    client, tools = region["client"], region["tools"]
    token = visibility.issue(tools.engine.state, POOLED_SOURCE)["token"]
    request = {"query": "zeppelin", "visible_after": token, "knowledge_bases": [KB]}
    outside = client.post("/search", json={**request, "knowledge_bases": [region["configured"]]})
    assert outside.status_code == 404, outside.text
    pending = client.post("/search", json=request)
    assert pending.status_code == 409, pending.text
    assert pending.json()["code"] == "PUBLICATION_PENDING"
    tools.engine.sync_source(POOLED_SOURCE, "incremental")
    result = client.post("/search", json=request)
    assert result.status_code == 200, result.text
    assert _sources(result.json()) == {POOLED_SOURCE}


def test_one_workspace_search_spans_knowledge_bases_with_a_share_each(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    from pheasant.services import workspace_search

    client, tools = region["client"], region["tools"]
    configured = region["configured"]
    question = {"query": "zeppelin launch gateway credentials", "max_results": 4}
    across = client.post("/search", json={**question, "knowledge_bases": ["*"]})
    assert across.status_code == 200, across.text
    payload = across.json()
    assert payload["workspace"]["knowledge_bases"] == [configured, KB]
    assert payload["workspace"]["per_knowledge_base"] == 2
    tagged = {hit["knowledge_base"] for hit in payload["results"]}
    assert tagged == {configured, KB}, "both knowledge bases answer"
    assert _sources(payload) == {"docs", POOLED_SOURCE}
    assert len(payload["results"]) <= 4

    only_pooled = client.post("/search", json={**question, "knowledge_bases": [KB]}).json()
    assert _sources(only_pooled) == {POOLED_SOURCE}
    unknown = client.post("/search", json={**question, "knowledge_bases": ["nope-kb"]})
    assert unknown.status_code == 404

    with kb_scope.searching_across(()):
        over_mcp = tools.search_context("", question["query"], max_results=4)
    assert {hit["knowledge_base"] for hit in over_mcp["results"]} == {configured, KB}
    named = tools.search_context(KB, question["query"], max_results=4)
    assert "workspace" not in named, "naming one knowledge base is an ordinary search"

    batch = client.post(
        "/search/batch", json={"queries": ["zeppelin", "gateway"], "knowledge_bases": ["*"]}
    ).json()
    assert {hit["knowledge_base"] for hit in batch["results"]} == {configured, KB}

    ranked = [{"knowledge_base": kb, "id": i} for i, kb in enumerate("aaaab")]
    assert [hit["id"] for hit in workspace_search.share(ranked, 3, 2)] == [0, 1, 4]
    assert [hit["id"] for hit in workspace_search.share(ranked, 4, 2)] == [0, 1, 2, 4]


def test_source_listings_are_scoped_on_both_surfaces(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    client, tools = region["client"], region["tools"]

    def names(payload: Any) -> set[str]:
        rows = payload if isinstance(payload, list) else payload.get("sources", [])
        return {str(row["name"]) for row in rows if not str(row["name"]).startswith("__")}

    assert names(client.get("/sources", headers={HEADER: KB}).json()) == {POOLED_SOURCE}
    assert POOLED_SOURCE not in names(client.get("/sources").json())
    assert names(tools.list_sources(KB)) == {POOLED_SOURCE}
    assert POOLED_SOURCE not in names(tools.list_sources(region["configured"]))


def test_another_knowledge_base_source_is_not_found_on_both_surfaces(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    client, tools = region["client"], region["tools"]

    over_http = client.get("/sources/docs/overview", headers={HEADER: KB})
    assert over_http.status_code == 404
    assert over_http.json()["code"] == "UNKNOWN_SOURCE"

    with pytest.raises(SourceNotFound) as refused:
        tools.describe_source(KB, "docs")
    assert str(refused.value) == over_http.json()["detail"]

    backwards = client.get(f"/sources/{POOLED_SOURCE}/overview")
    assert backwards.status_code == 404
    assert backwards.json()["code"] == "UNKNOWN_SOURCE"


def test_an_unknown_knowledge_base_is_refused_alike(region: dict[str, Any]) -> None:
    client, tools = region["client"], region["tools"]
    over_http = client.post("/search", json={"query": "anything"}, headers={HEADER: "nope-kb"})
    assert over_http.status_code == 404
    assert over_http.json()["code"] == "UNKNOWN_KNOWLEDGE_BASE"
    assert client.post("/k/nope-kb/search", json={"query": "x"}).status_code == 404

    with pytest.raises(UnknownKnowledgeBase) as refused:
        tools.search_context("nope-kb", "anything")
    assert str(refused.value) == over_http.json()["detail"]


def test_the_graph_views_show_each_knowledge_base_its_own_sources(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    client = region["client"]
    pooled = client.get("/graph", headers={HEADER: KB})
    assert pooled.status_code == 200, pooled.text
    assert {n.get("source_id") for n in pooled.json()["nodes"]} <= {POOLED_SOURCE}
    assert pooled.json()["scope"]["knowledge_base"] == KB
    configured = client.get("/graph").json()
    assert POOLED_SOURCE not in {n.get("source_id") for n in configured["nodes"]}

    summary = client.get("/graph/diagnostics", headers={HEADER: KB})
    assert summary.status_code == 200, summary.text
    assert summary.json()["scope"]["sources"] == [POOLED_SOURCE]

    # What is still the whole region's: the exports, and every source's outline.
    for path in ("/graph/export/node-link-json", "/taxonomy"):
        refused = client.get(path, headers={HEADER: KB})
        assert refused.status_code == 409
        assert refused.json()["code"] == "KNOWLEDGE_BASE_SCOPE_UNSUPPORTED"
    one = client.get("/taxonomy", params={"source": POOLED_SOURCE}, headers={HEADER: KB})
    assert one.status_code == 200, one.text
    other = client.get("/taxonomy", params={"source": "docs"}, headers={HEADER: KB})
    assert other.status_code == 404


def test_the_configured_knowledge_base_has_no_lifecycle(region: dict[str, Any]) -> None:
    response = region["client"].delete(f"/knowledge-bases/{region['configured']}")
    assert response.status_code == 409
    assert response.json()["code"] == "CONFIGURED_KNOWLEDGE_BASE"
    with pytest.raises(ConfiguredKnowledgeBase):
        region["tools"].manage_knowledge_base(region["configured"], "archive")


def test_an_archived_knowledge_base_is_read_only_until_restored(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    client, tools = region["client"], region["tools"]
    archived = client.post(f"/knowledge-bases/{KB}/archive").json()
    assert archived["lifecycle"] == "archived"
    try:
        with pytest.raises(KnowledgeBaseArchived):
            tools.register_source(
                KB, "more", "markdown_folder", path=str(region["workspace"] / "launch")
            )
        still = client.post("/search", json={"query": "zeppelin"}, headers={HEADER: KB})
        assert still.status_code == 200
        assert _sources(still.json()) <= {POOLED_SOURCE}
    finally:
        restored = tools.manage_knowledge_base(KB, "restore")["knowledge_base"]
    assert restored["lifecycle"] == "active"


def test_the_overview_says_what_each_knowledge_base_costs_to_hold(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    client, tools = region["client"], region["tools"]
    over_http = client.get("/knowledge-bases/overview")
    assert over_http.status_code == 200, over_http.text
    entries = {entry["id"]: entry for entry in over_http.json()["knowledge_bases"]}
    held = {
        str(dict(row)["kb"]): int(dict(row)["n"])
        for row in tools.state.rows(
            "SELECT s.knowledge_base_id AS kb, COUNT(c.id) AS n FROM chunks c "
            "JOIN sources s ON s.id=c.source_id GROUP BY s.knowledge_base_id"
        )
    }
    pooled, configured = entries[KB]["storage"], entries[region["configured"]]["storage"]
    assert pooled["chunks"] == held[KB] > 0
    assert configured["chunks"] >= 1
    # Embeddings are off on the standalone table: no vector bytes, said as zero.
    assert pooled["vector_bytes"] == {"disk": 0, "resident": 0, "dimensions": None}
    estimate = pooled["postgres_bytes"]["estimate"]
    assert estimate is not None and estimate > 0
    totals = over_http.json()["totals"]["storage"]
    assert totals["chunks"] == sum(e["storage"]["chunks"] for e in entries.values())
    assert totals["postgres_content_bytes"] >= estimate

    over_mcp = tools.list_knowledge_bases(overview=True)
    by_id = {entry["id"]: entry for entry in over_mcp["knowledge_bases"]}
    assert by_id[KB]["storage"]["chunks"] == pooled["chunks"]


def test_a_pooled_knowledge_base_at_its_own_limit_takes_no_more(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    client, tools, config = region["client"], region["tools"], region["config"]
    config.knowledge_bases.pooled_limit_gb = 10 / size_limit.BYTES_PER_GB  # ten bytes
    try:
        skipped = tools.engine.sync_source(POOLED_SOURCE, "incremental")
        assert skipped.status == "skipped"
        assert skipped.details["reason"] == "knowledge base full"
        assert skipped.details["knowledge_base"] == KB
        # The configured knowledge base is held to the region's limit alone.
        assert tools.engine.sync_source("docs", "incremental").status != "skipped"
        refused = client.post(
            "/ingest/submit",
            json={"documents": [{"relative_path": "more.md", "text": "# More\n\nzeppelin\n"}]},
            headers={HEADER: KB},
        )
        assert refused.status_code == 507, refused.text
        assert refused.json()["code"] == "KNOWLEDGE_BASE_FULL"
        overview = client.get("/knowledge-bases/overview").json()
        entry = next(e for e in overview["knowledge_bases"] if e["id"] == KB)
        assert entry["storage"]["limit_used"] > 1
        assert (
            "limit_used"
            not in next(e for e in overview["knowledge_bases"] if e["id"] == region["configured"])[
                "storage"
            ]
        )
    finally:
        config.knowledge_bases.pooled_limit_gb = 0.0
    assert tools.engine.sync_source(POOLED_SOURCE, "incremental").status != "skipped"


def test_mcp_creates_and_manages_a_knowledge_base(region: dict[str, Any]) -> None:
    tools = region["tools"]
    created = tools.create_knowledge_base("Scratch pad", placement="pool", ttl_days=1)
    assert created["placement"] == "pool"
    assert created["knowledge_base"]["id"] == "scratch-pad"
    assert created["knowledge_base"]["kind"] == "short"

    pinned = tools.manage_knowledge_base("scratch-pad", "update", pinned=True)
    assert pinned["knowledge_base"]["kind"] == "long"
    assert pinned["knowledge_base"]["expires_at"] is None

    scheduled = tools.manage_knowledge_base("scratch-pad", "remove")["knowledge_base"]
    assert scheduled["lifecycle"] == "purge_scheduled"
    assert scheduled["purge_after"]
    back = tools.manage_knowledge_base("scratch-pad", "cancel_removal")["knowledge_base"]
    assert back["lifecycle"] == "archived"


def test_the_beat_archives_what_expired_and_removes_what_is_due(region: dict[str, Any]) -> None:
    tools, client = region["tools"], region["client"]
    services = tools.services
    kb_service.create(services, kb_service.CreateRequest(name="Brief sprint", ttl_days=2))
    tools.register_source(
        "brief-sprint", "notes", "markdown_folder", path=str(region["workspace"] / "launch")
    )
    removed: list[str] = []

    def remove_source(name: str) -> None:
        removed.append(name)
        services.state.delete_source(name)

    later = datetime.now(UTC) + timedelta(days=3)
    first = kb_service.beat(services, remove_source, now=later)
    assert "brief-sprint" in first["archived"]
    assert kb_service.describe(services, "brief-sprint")["lifecycle"] == "archived"

    kb_service.schedule_purge(services, "brief-sprint")
    much_later = later + timedelta(days=3)  # inside Q3 launch's 14 days
    second = kb_service.beat(services, remove_source, now=much_later)
    assert second["purged"] == ["brief-sprint"]
    assert removed == ["brief-sprint~notes"]

    gone = client.get("/knowledge-bases/brief-sprint")
    assert gone.status_code == 404
    assert gone.json()["code"] == "UNKNOWN_KNOWLEDGE_BASE"
    assert "brief-sprint" not in {
        entry["id"] for entry in client.get("/knowledge-bases").json()["knowledge_bases"]
    }


def test_an_admin_removes_a_knowledge_base_now_without_the_grace_period(
    region: dict[str, Any],
) -> None:
    from pheasant.services import audit

    tools, client = region["tools"], region["client"]
    services = tools.services
    kb_service.create(services, kb_service.CreateRequest(name="Hot fix"))
    tools.register_source(
        "hot-fix", "notes", "markdown_folder", path=str(region["workspace"] / "launch")
    )
    removed: list[str] = []

    def remove_source(name: str) -> None:
        removed.append(name)
        services.state.delete_source(name)

    # Naming it again is the confirmation; anything else removes nothing.
    with pytest.raises(RemovalConfirmationRequired):
        kb_service.remove_now(services, "hot-fix", None, remove_source)
    with pytest.raises(RemovalConfirmationRequired):
        kb_service.remove_now(services, "hot-fix", "hot-fi", remove_source)
    assert removed == []
    assert kb_service.describe(services, "hot-fix")["lifecycle"] == "active"

    done = kb_service.remove_now(services, "hot-fix", "hot-fix", remove_source)
    assert done["lifecycle"] == "purged"
    assert done["finished"] is True
    assert removed == ["hot-fix~notes"]
    assert client.get("/knowledge-bases/hot-fix").status_code == 404

    events = audit.list_events(services.state, action="knowledge_base.removed_now")["events"]
    assert events and events[0]["entity_id"] == "hot-fix"
    assert events[0]["details"]["sources"] == ["hot-fix~notes"]


def test_remove_now_refuses_the_configured_knowledge_base_and_an_unconfirmed_call(
    region: dict[str, Any],
) -> None:
    tools, client = region["tools"], region["client"]
    configured = region["configured"]
    with pytest.raises(ConfiguredKnowledgeBase):
        kb_service.remove_now(tools.services, configured, configured, lambda name: None)

    kb_service.create(tools.services, kb_service.CreateRequest(name="Keep me"))
    refused = client.post("/knowledge-bases/keep-me/remove-now", json={})
    assert refused.status_code == 422, refused.text
    assert refused.json()["code"] == "REMOVAL_CONFIRMATION_REQUIRED"
    with pytest.raises(ValueError, match="REMOVAL_CONFIRMATION_REQUIRED|confirm"):
        tools.manage_knowledge_base("keep-me", "remove_now", confirm="nope")
    assert kb_service.describe(tools.services, "keep-me")["lifecycle"] == "active"

    done = client.post("/knowledge-bases/keep-me/remove-now", json={"confirm": "keep-me"})
    assert done.status_code == 200, done.text
    assert done.json()["finished"] is True
    assert client.get("/knowledge-bases/keep-me").status_code == 404


def test_every_refusal_is_a_service_error_in_the_contract_table() -> None:
    from pheasant.readiness.contract import refusal_codes

    codes = {entry["code"] for entry in refusal_codes()}
    for code in (
        "KNOWLEDGE_BASE_EXISTS",
        "KNOWLEDGE_BASE_ARCHIVED",
        "KNOWLEDGE_BASES_DISABLED",
        "KNOWLEDGE_BASE_LIMIT",
        "CONFIGURED_KNOWLEDGE_BASE",
        "KNOWLEDGE_BASE_SCOPE_UNSUPPORTED",
        "REMOVAL_CONFIRMATION_REQUIRED",
    ):
        assert code in codes
    assert issubclass(KnowledgeBaseArchived, ServiceError)


def test_starter_questions_come_only_from_the_knowledge_base_asked_about(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    """Ask as you add's start screen met pooled knowledge bases: each lists its own."""

    client = region["client"]
    pooled = client.get("/assistant/suggestions", headers={HEADER: KB})
    assert pooled.status_code == 200, pooled.text
    questions = pooled.json()["questions"]
    assert questions, "the pooled source offers no starter; the test proves nothing"
    assert {q["source"] for q in questions} == {POOLED_SOURCE}
    # The knowledge base reads its source as `notes`, never `q3-launch~notes`.
    assert not any("~" in q["question"] for q in questions)

    configured = client.get("/assistant/suggestions").json()["questions"]
    assert POOLED_SOURCE not in {q["source"] for q in configured}


def test_a_finished_sync_stores_a_pooled_guide_where_its_answers_read_it(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    from pheasant.services import source_guides
    from pheasant.sync.change_feed import Change

    services = region["tools"].services
    services.state.execute("DELETE FROM source_guides WHERE source_name = ?", (POOLED_SOURCE,))
    change = Change(id="e1", source_id=POOLED_SOURCE, status="healthy", finished_at="", details={})
    assert source_guides.consume(services, [change]) == 1

    citation = [{"source_id": POOLED_SOURCE}]
    offered = source_guides.next_questions(services, KB, "anything else", citation)
    assert offered and {q["source"] for q in offered} == {POOLED_SOURCE}
    # Not under the configured knowledge base, where no pooled answer looks.
    assert not source_guides._stored(services, region["configured"], POOLED_SOURCE)


def test_a_submission_can_be_synced_by_the_name_it_returns(region: dict[str, Any]) -> None:
    """`submit_documents` names the next step as a sync of its source, so the
    source exists once something is accepted.

    It did not: the first submission to a new name was accepted and then
    `sync_source` refused it as an unknown source, on the configured knowledge
    base and on every pooled one (the hosted region's kb-dev never indexed one).
    """

    tools = region["tools"]
    tools.create_knowledge_base("Dev pad", placement="pool")
    for kb in (region["configured"], "dev-pad"):
        submitted = tools.submit_documents(
            kb,
            [{"relative_path": "heron.md", "text": "# Heron\n\nThe heron protocol pours.\n"}],
            source_name="drafts",
        )
        name = submitted["source_name"]
        assert name == ("drafts" if kb == region["configured"] else "dev-pad~drafts")
        result = tools.sync_source(kb, name)
        assert result["status"] == "healthy", result
        hits = tools.search_context(kb, "heron protocol", source_name=name)["results"]
        assert any("heron.md" in str(hit.get("provenance")) for hit in hits), hits


def test_an_artifact_kept_in_a_pooled_knowledge_base_is_that_one_s(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    """Saved work lands in the knowledge base it was made in, and only there.

    It landed in the configured knowledge base's `artifacts` source whatever
    the switcher said, so a team's saved reports showed up in everyone's
    personal knowledge base and not in the team's.
    """

    client, tools = region["client"], region["tools"]
    saved = client.post(
        "/artifacts",
        headers={HEADER: KB},
        json={
            "title": "Mooring checklist",
            "markdown": "# Mooring checklist\n\nThe zeppelin mooring drill has four steps.\n",
            "sync": False,
        },
    )
    assert saved.status_code == 200, saved.text
    kept = saved.json()["id"]
    pooled = client.get("/artifacts", headers={HEADER: KB}).json()
    assert pooled["source"] == f"{KB}~artifacts"
    assert kept in {row["id"] for row in pooled["artifacts"]}
    configured = client.get("/artifacts").json()
    assert configured["source"] == "artifacts"
    assert kept not in {row["id"] for row in configured["artifacts"]}
    assert tools.state.get_source(f"{KB}~artifacts"), "it landed in the pooled source"
    assert not kb_scope.owns(
        tools.state, region["configured"], f"{KB}~artifacts", region["configured"]
    )


def test_an_mcp_tool_runs_in_the_knowledge_base_it_names() -> None:
    from pheasant.mcp_server.kb_binding import bound_to

    with bound_to("list_artifacts", {"knowledge_base": KB}):
        assert kb_scope.requested() == KB
    assert kb_scope.requested() is None
    # Creating or managing one names it as the subject, not as where to run.
    with bound_to("manage_knowledge_base", {"knowledge_base": KB}):
        assert kb_scope.requested() is None


def test_the_artifact_scope_names_each_knowledge_base_s_own_source() -> None:
    from pheasant.services import artifact_scope

    assert artifact_scope.source_for("main", "main") == "artifacts"
    assert artifact_scope.source_for(KB, "main") == f"{KB}~artifacts"
    assert artifact_scope.is_artifacts_source(f"{KB}~artifacts")
    assert artifact_scope.is_artifacts_source("artifacts")
    assert not artifact_scope.is_artifacts_source(POOLED_SOURCE)


def test_a_pooled_overview_names_its_own_knowledge_base(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    client, tools = region["client"], region["tools"]
    over_http = client.get("/knowledge-base/overview", headers={HEADER: KB}).json()
    assert over_http["knowledge_base"] == KB
    assert over_http["name"] == "Q3 launch"
    assert over_http["name"] != region["config"].knowledge_base_name
    assert tools.describe_knowledge_base(KB)["name"] == "Q3 launch"
    configured = client.get("/knowledge-base/overview").json()
    assert configured["name"] == region["config"].knowledge_base_name


def test_the_ask_pane_overview_lists_only_the_knowledge_base_s_own_sources(
    region: dict[str, Any], launched: dict[str, Any]
) -> None:
    """`/overview` feeds the Ask pane's source rail; it was the one listing left unscoped."""

    client = region["client"]

    def names(payload: dict[str, Any]) -> set[str]:
        return {str(row["name"]) for row in payload["sources"] if not row["name"].startswith("__")}

    pooled = client.get("/overview", headers={HEADER: KB}).json()
    assert POOLED_SOURCE in names(pooled)
    assert all(name.startswith(f"{KB}~") for name in names(pooled)), names(pooled)
    configured = client.get("/overview").json()
    assert POOLED_SOURCE not in names(configured) and "docs" in names(configured)
    assert pooled["indexed_artifacts"] >= len(LAUNCH), "counts its own documents"
    assert configured["indexed_artifacts"] > 0


def test_removal_preflight_requires_acknowledgement(region: dict[str, Any]) -> None:
    import json

    from pheasant.persistence import fluid as fluid_storage

    tools, client = region["tools"], region["client"]
    state = tools.services.state
    kb_service.create(tools.services, kb_service.CreateRequest(name="Dependent target"))
    fluid_storage.initialize(state)
    owner = json.dumps(["tenant", "private-owner", "workspace", None])
    try:
        with state.backend.conn as conn:
            conn.execute(
                "INSERT INTO fluid_heads(owner,id,revision,expression) VALUES(?,?,?,?)",
                (owner, "private-build", 1, json.dumps({"type": "leaf", "kb": "dependent-target"})),
            )
        impact = client.get("/knowledge-bases/dependent-target/removal-impact")
        assert impact.status_code == 200, impact.text
        assert impact.json()["has_dependents"] is True
        assert impact.json()["dependents"] == []
        assert impact.json()["other_dependents"] is True
        preflight = tools.manage_knowledge_base("dependent-target", "removal_impact")
        assert preflight["knowledge_base"]["has_dependents"] is True
        denied = client.delete("/knowledge-bases/dependent-target")
        assert denied.status_code == 409
        assert denied.json()["code"] == "DEPENDENTS_ACKNOWLEDGEMENT_REQUIRED"
        denied_now = client.post(
            "/knowledge-bases/dependent-target/remove-now", json={"confirm": "dependent-target"}
        )
        assert denied_now.status_code == 409
        assert denied_now.json()["code"] == "DEPENDENTS_ACKNOWLEDGEMENT_REQUIRED"
        scheduled = client.delete("/knowledge-bases/dependent-target?acknowledge_dependents=true")
        assert scheduled.status_code == 200
    finally:
        with state.backend.conn as conn:
            conn.execute("DELETE FROM fluid_heads WHERE owner=?", (owner,))
