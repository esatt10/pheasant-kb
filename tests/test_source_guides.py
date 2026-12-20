"""Source guides: what a source covers and questions it can answer, model-free.

`services/source_guides.py`. The promises held here:

- a guide is read off indexing (headings, entities) and every question it
  offers was checked against a search scoped to its source;
- it is a row, never indexed: no search returns it, and it rides
  ``describe_source`` identically over HTTP and MCP;
- it is rebuilt when the source changes and reused when it has not;
- answers carry next questions from the cited sources' stored guides, and the
  chat's starter questions come from the guides too, all without a model.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import retrieval, source_guides

DEPLOYS = (
    "# Deploys\n\n## Freeze windows\n\n"
    "Deploys freeze on Fridays after 3pm while the release train is cut.\n\n"
    "## Rollback\n\nA rollback restores the previous release train within minutes.\n"
)
WORKERS = (
    "# Workers\n\n## Queue depth\n\n"
    "Workers scale on queue depth, adding one replica per hundred waiting tasks.\n"
)


@pytest.fixture()
def region(tmp_path: Path) -> dict[str, Any]:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "deploys.md").write_text(DEPLOYS, encoding="utf-8")
    (workspace / "workers.md").write_text(WORKERS, encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "defaults": "standalone",
                "name": "guides",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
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
    client = TestClient(create_app(config, config_path=str(tmp_path / "pheasant.yaml")))
    return {"config": config, "tools": tools, "client": client, "workspace": workspace}


def _overview(region: dict[str, Any]) -> dict[str, Any]:
    response = region["client"].get("/sources/docs/overview")
    assert response.status_code == 200, response.text
    return response.json()


def test_a_guide_names_the_sources_sections_and_questions_it_can_answer(region):
    guide = _overview(region)["guide"]

    assert guide["source"] == "docs"
    assert guide["documents"] == 2
    assert guide["model_written"] is False
    headings = {entry["heading"] for entry in guide["headings"]}
    assert {"Freeze windows", "Rollback", "Queue depth"} <= headings
    assert guide["questions"], guide
    assert all(q.startswith(("What is ", "How does ")) for q in guide["questions"])
    assert not any(re.match(r"What does .* say about", q) for q in guide["questions"])
    assert len(guide["questions"]) <= source_guides.MAX_QUESTIONS


def test_site_navigation_is_never_a_starter_question(region):
    for i in range(3):
        (region["workspace"] / f"news{i}.md").write_text(
            "# FEATURED STORIES\n\n## Your Privacy Choices\n\n"
            "## Publishing featured stories safely\n\nEditors review each story.\n",
            encoding="utf-8",
        )
    region["tools"].engine.sync_source("docs", "incremental")
    guide = _overview(region)["guide"]
    headings = {row["heading"] for row in guide["headings"]}
    assert "Publishing featured stories safely" in headings
    assert headings.isdisjoint({"FEATURED STORIES", "Your Privacy Choices"})
    assert not any(
        "FEATURED STORIES" in q or "Your Privacy Choices" in q for q in guide["questions"]
    )
    assert source_guides._heading_of("Featured   Stories:") is None
    services = region["tools"].services
    services.state.execute("UPDATE source_guides SET generation='previous-rules'")
    assert not source_guides.next_questions(
        services, region["config"].knowledge_base_id, "q", [{"source_id": "docs"}]
    )


def test_a_code_comment_or_a_rule_is_not_a_heading(region):
    """A ``#`` line in code is a comment, and a row of dashes names nothing.

    On the hosted region a repository's guide was led by ``# -----`` rules
    from Python files, and its starter questions asked what the source says
    about them.
    """

    workspace = region["workspace"]
    (workspace / "tool.py").write_text(
        "# ---------------------------------------------------------------\n"
        "# Freeze the release train\n"
        "def freeze():\n    return True\n",
        encoding="utf-8",
    )
    (workspace / "notes.md").write_text(
        "# Notes on rollout\n\n## ==========\n\n## Canary hosts\n\n"
        "Canary hosts take the release first.\n",
        encoding="utf-8",
    )
    region["config"].sources[0].include = ["**/*.md", "**/*.py"]
    region["tools"].engine.sync_source("docs", "incremental")
    region["tools"].services.state.execute("DELETE FROM source_guides")
    guide = _overview(region)["guide"]

    headings = {entry["heading"] for entry in guide["headings"]}
    assert "Canary hosts" in headings
    assert "Freeze the release train" not in headings
    assert not any(set(h) <= set("-=#_* ") for h in headings), headings
    assert not any("---" in q or "===" in q for q in guide["questions"])


def test_a_question_no_scoped_search_can_answer_is_dropped(region, monkeypatch):
    real = retrieval.search

    def search(context: Any, request: retrieval.SearchRequest) -> dict[str, Any]:
        if request.query == "Rollback":
            return {"results": []}
        return real(context, request)

    monkeypatch.setattr(retrieval, "search", search)
    region["tools"].services.state.execute("DELETE FROM source_guides")
    questions = _overview(region)["guide"]["questions"]

    assert "How does Rollback work?" not in questions
    assert "What is Freeze windows?" in questions


def test_the_guide_is_stored_reused_and_rebuilt_when_the_source_changes(region):
    first = _overview(region)["guide"]
    state = region["tools"].services.state
    stored = state.rows("SELECT generation, guide_json FROM source_guides")
    assert [row["generation"] for row in stored] == [first["generation"]]
    assert json.loads(stored[0]["guide_json"])["built_at"] == first["built_at"]

    # Unchanged source: the stored row answers, nothing is rebuilt.
    assert _overview(region)["guide"]["built_at"] == first["built_at"]

    (region["workspace"] / "billing.md").write_text(
        "# Billing\n\n## Invoices\n\nInvoices are issued on the first of the month.\n",
        encoding="utf-8",
    )
    region["tools"].engine.sync_source("docs", "incremental")
    second = _overview(region)["guide"]

    assert second["generation"] != first["generation"]
    assert second["documents"] == 3
    assert "Invoices" in {entry["heading"] for entry in second["headings"]}


def test_both_surfaces_carry_the_same_guide_and_no_search_returns_it(region):
    http = _overview(region)["guide"]
    kb = region["config"].knowledge_base_id
    mcp = region["tools"].describe_source(kb, "docs")["guide"]
    assert mcp == http

    question = http["questions"][0]
    found = region["client"].post("/search", json={"query": question, "max_results": 20})
    assert found.status_code == 200, found.text
    for hit in found.json()["results"]:
        assert "source_guides" not in json.dumps(hit)
        assert not str(hit.get("text") or hit.get("snippet") or "").startswith("What does docs")


def test_the_chat_opens_on_checked_starter_questions(region):
    response = region["client"].get("/assistant/suggestions")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["questions"]
    guide = _overview(region)["guide"]
    assert all(entry["source"] == "docs" for entry in body["questions"])
    assert {entry["question"] for entry in body["questions"]} <= set(guide["questions"])


def test_an_answer_offers_next_questions_from_its_sources_guides(region):
    guide = _overview(region)["guide"]  # builds and stores it
    asked = guide["questions"][0]
    response = region["client"].post("/assistant/chat", json={"question": asked})
    assert response.status_code == 200, response.text
    answer = response.json()

    assert answer["citations"], answer
    suggestions = answer["suggestions"]
    assert 0 < len(suggestions) <= 3
    assert asked not in {entry["question"] for entry in suggestions}
    assert {entry["question"] for entry in suggestions} <= set(guide["questions"])

    kb = region["config"].knowledge_base_id
    via_mcp = region["tools"].ask_knowledge_base(kb, asked)
    assert via_mcp["suggestions"] == suggestions


def test_next_questions_read_stored_guides_only(region, monkeypatch):
    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("next questions must not search")

    monkeypatch.setattr(retrieval, "search", refuse)
    citations = [{"source_id": "docs"}]
    kb = region["config"].knowledge_base_id

    # No stored guide yet: nothing, and no search to build one.
    assert source_guides.next_questions(region["tools"].services, kb, "q", citations) == []


def test_a_finished_sync_rebuilds_the_stored_guide_through_the_change_feed(region):
    from pheasant.services import watch_recheck

    services = region["tools"].services
    first = _overview(region)["guide"]
    feed = watch_recheck.runner(services, watches=False)
    source_guides.register(feed, services)
    feed.tick()  # a new consumer starts at the newest sync

    (region["workspace"] / "billing.md").write_text(
        "# Billing\n\n## Invoices\n\nInvoices are issued on the first of the month.\n",
        encoding="utf-8",
    )
    region["tools"].engine.sync_source("docs", "incremental")
    assert feed.tick().get(source_guides.CONSUMER) == 1

    stored = json.loads(
        services.state.rows("SELECT guide_json FROM source_guides")[0]["guide_json"]
    )
    assert stored["generation"] != first["generation"]
    assert "Invoices" in {entry["heading"] for entry in stored["headings"]}


def test_a_date_or_a_figure_heavy_line_is_not_a_heading_and_names_rank_first():
    """A web page's text yields date lines and addresses as often as sections.

    On the hosted region a web collection's guide was led by
    ``15 December 2023`` and a street address: ties sorted by text, and digits
    sort before letters.
    """

    assert source_guides._heading_of("15 December 2023; 17 October 2018") is None
    assert source_guides._heading_of("2023-12-15") is None
    assert source_guides._heading_of("Token rotation") == "Token rotation"
    assert source_guides._heading_of("OAuth 2.0 scopes") == "OAuth 2.0 scopes"
    ranked = source_guides._ranked(
        {"1600 Amphitheatre Parkway": {"a"}, "Token rotation": {"b"}, "Scopes": {"c"}}
    )
    assert [entry["heading"] for entry in ranked] == [
        "Scopes",
        "Token rotation",
        "1600 Amphitheatre Parkway",
    ]


def test_under_access_rules_next_questions_come_from_the_cited_documents(region):
    """Under ACL enforcement no guide is stored, so nothing was ever offered.

    pheasant-kb enforces ACLs, and every answer there carried no suggestions.
    The cited documents' own headings are what the caller was allowed to read.
    """

    services = region["tools"].services
    kb = region["config"].knowledge_base_id
    found = retrieval.search(
        services, retrieval.SearchRequest(query="rollback release train", max_results=5)
    )["results"]
    assert found
    region["config"].security.acl_enforced = True
    services.state.execute("DELETE FROM source_guides")

    asked = "How do rollbacks work?"
    suggestions = source_guides.next_questions(services, kb, asked, found)

    assert 0 < len(suggestions) <= 3, suggestions
    questions = [entry["question"] for entry in suggestions]
    assert all(q.startswith(("What is ", "How does ")) for q in questions)
    assert not any(re.match(r"What does .* say about", q) for q in questions)
    assert any("Freeze windows" in q or "Rollback" in q for q in questions), questions
    assert services.state.rows("SELECT 1 FROM source_guides") == []
    assert source_guides.next_questions(services, kb, asked, []) == []


def test_a_question_heading_is_not_offered_and_named_sections_come_before_one_word_ones(
    region,
):
    """On pheasant-kb an answer offered "What does pheasant-kb say about What is in it?".

    A heading that is a question leans on its document for its subject, and a
    one-word heading ("Build") read as the least useful of the three offered.
    """

    assert source_guides._heading_of("What is in it?") is None
    assert source_guides._heading_of("Build") == "Build"

    (region["workspace"] / "image.md").write_text(
        "# Image\n\n## Build\n\nThe image builds from the official base.\n\n"
        "## What is in it?\n\nPostgreSQL and the BM25 extension.\n\n"
        "## Upgrade from the old image\n\nDump the old database and restore it.\n",
        encoding="utf-8",
    )
    services = region["tools"].services
    region["tools"].engine.sync_source("docs", "incremental")
    found = retrieval.search(
        services, retrieval.SearchRequest(query="official base BM25 extension", max_results=5)
    )["results"]
    region["config"].security.acl_enforced = True
    services.state.execute("DELETE FROM source_guides")

    questions = [
        entry["question"]
        for entry in source_guides.next_questions(
            services, region["config"].knowledge_base_id, "How is the image built?", found
        )
    ]

    assert questions, found
    assert not any("What is in it" in q for q in questions), questions
    assert questions[0] == "How do I upgrade from the old image?", questions


@pytest.mark.parametrize(
    "heading",
    [
        "Related",
        "Sources",
        "Example Usage",
        "Four",
        "first",
        "4",
        "iv",
        "Details",
        "Input",
        "Rollback",
    ],
)
def test_generic_ordinal_and_lone_words_are_not_subjects(heading):
    assert not source_guides.askable(heading)


@pytest.mark.parametrize(
    "heading", ["Attributes Reference", "See also", "2. Table of Contents", "Examples"]
)
def test_generic_section_names_are_not_headings(heading):
    assert source_guides._heading_of(heading) is None
    assert not source_guides.askable(heading, entity=True)


def test_symbols_phrases_and_entities_are_subjects():
    assert source_guides.askable("freeze_release")
    assert source_guides.askable("SyncEngine.sync_source()")
    assert source_guides.askable("`rollback`")
    assert source_guides.askable("Queue depth")
    assert source_guides.askable("Kubernetes", entity=True)
    assert not source_guides.askable("Kubernetes")
    assert source_guides.phrase("freeze_release") == "How does freeze_release work?"
    assert source_guides.phrase("Token rotation") == "How does Token rotation work?"
    assert source_guides.phrase("Queue depth") == "What is Queue depth?"


def test_a_guide_never_asks_what_the_source_says_about_generic_headings(region):
    (region["workspace"] / "generic.md").write_text(
        "# Generic\n\n## Related\n\nRollback notes here.\n\n## Sources\n\nRollback.\n\n"
        "## Example Usage\n\nRollback example.\n\n## Four\n\nRollback four.\n",
        encoding="utf-8",
    )
    region["tools"].engine.sync_source("docs", "incremental")
    questions = _overview(region)["guide"]["questions"]
    assert questions
    assert not any(re.search(r"Related|Sources|Example Usage|Four", q) for q in questions)
    assert not any(re.match(r"What does .* say about", q) for q in questions)


def test_verified_companion_questions_are_preferred(region, monkeypatch):
    from pheasant.persistence import question_companions

    def current(state: Any, ids: list[str]) -> dict[str, Any]:
        return {
            ids[0]: {
                "status": "ready",
                "questions": [{"question": "When do deploys freeze?"}],
            },
            ids[1]: {"status": "pending", "questions": [{"question": "Unverified?"}]},
        }

    monkeypatch.setattr(question_companions, "list_current", current)
    questions = _overview(region)["guide"]["questions"]
    assert questions[0] == "When do deploys freeze?"
    assert "Unverified?" not in questions
