"""The web in a plain search: ``web`` on ``search_context`` and ``POST /search``.

A search that does not ask is the search it always was, with no ``web`` key.
One that asks gets a web arm beside the index (and any live sources), at low
effort unless it names one, and a ``web`` block saying what was searched and
read, or why nothing was: the region's web research switch is the operator's
consent, and no search service connected is said the same way. Both are
answers from the index, never refusals. The search service and the page
reader are fixtures, so nothing reaches the network.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import agentic_web
from pheasant.services.errors import InvalidRequest
from pheasant.web.reader import Page
from pheasant.web.search import SearchHit

QUESTION = "streaming replies pheasant client release"
PAGES = {
    "https://alpha.example.org/notes": "Release notes: streaming replies come to the client.",
    "https://beta.example.org/blog": "The pheasant client release ships Tuesday.",
}


class FakeSearch:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def search(self, query: str, count: int = 6, *, time_range: str | None = None):
        self.queries.append(query)
        return [SearchHit(url=url, title=url.split("/")[2]) for url in PAGES][:count]


class FakeReader:
    def read(self, url: str) -> Page:
        return Page(url=url, title=url.split("/")[2], text=PAGES[url], read_at=0.0, requested=url)


def _config(tmp_path: Path, mode: str) -> PheasantConfig:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "client.md").write_text(
        "# Client\n\nThe pheasant client release notes live here.\n", encoding="utf-8"
    )
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "webkb",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "server": {"host": "127.0.0.1"},
            "storage": {"graph_snapshots": False},
            "assistant": {"web": {"mode": mode}},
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


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> FakeSearch:
    from pheasant.web import reader, search

    fake = FakeSearch()
    monkeypatch.setattr(search, "provider_for", lambda *_a, **_k: fake)
    monkeypatch.setattr(
        reader.PageReader, "from_settings", classmethod(lambda cls, *a, **k: FakeReader())
    )
    return fake


def _tools(tmp_path: Path, mode: str = "always") -> PheasantTools:
    tools = PheasantTools(_config(tmp_path, mode))
    tools.engine.sync_source("docs", "full")
    return tools


def test_a_search_that_does_not_ask_carries_no_web_block(tmp_path: Path, wired: FakeSearch) -> None:
    tools = _tools(tmp_path)
    kb = tools.config.knowledge_base_id
    plain = tools.search_context(kb, QUESTION)
    off = tools.search_context(kb, QUESTION, web=False)
    assert "web" not in plain and "web" not in off
    assert not wired.queries
    assert all(hit.get("origin") != "web" for hit in plain["results"])


def test_a_search_that_asks_gets_web_pages_beside_the_index(
    tmp_path: Path, wired: FakeSearch
) -> None:
    tools = _tools(tmp_path)
    payload = tools.search_context(tools.config.knowledge_base_id, QUESTION, web=True)
    block = payload["web"]
    assert block["asked"] is True and block["ran"] is True
    assert block["effort"] == "low" and block["queries"] == [QUESTION]
    assert len(block["read"]) == 2  # low effort: one search, two pages
    web_hits = [hit for hit in payload["results"] if hit.get("origin") == "web"]
    assert {hit["url"] for hit in web_hits} == set(PAGES)
    assert any(hit.get("origin") != "web" for hit in payload["results"]), "the index answered too"
    assert payload["counts"]["web"] == 2 and "live" not in payload["counts"]
    assert "live" not in payload


def test_an_effort_is_honoured_and_a_typo_is_refused(tmp_path: Path, wired: FakeSearch) -> None:
    tools = _tools(tmp_path)
    kb = tools.config.knowledge_base_id
    assert tools.search_context(kb, QUESTION, web="high")["web"]["effort"] == "high"
    with pytest.raises(InvalidRequest):
        tools.search_context(kb, QUESTION, web="lots")
    assert agentic_web.search_effort("on") == "low"
    assert agentic_web.search_effort("off") is None


def test_the_regions_switch_off_sends_nothing_and_says_why(
    tmp_path: Path, wired: FakeSearch
) -> None:
    tools = _tools(tmp_path, mode="off")
    payload = tools.search_context(tools.config.knowledge_base_id, QUESTION, web=True)
    assert payload["web"] == {
        "asked": True,
        "ran": False,
        "effort": "low",
        "reason": "web research is off in this region",
    }
    assert not wired.queries
    assert payload["results"], "the search still answers from the index"


def test_no_search_service_is_said_not_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.web import search

    monkeypatch.setattr(search, "provider_for", lambda *_a, **_k: None)
    tools = _tools(tmp_path)
    payload = tools.search_context(tools.config.knowledge_base_id, QUESTION, web=True)
    assert payload["web"]["reason"] == "no web search service is connected"


def test_a_source_scope_keeps_the_web_pages_it_asked_for(tmp_path: Path, wired: FakeSearch) -> None:
    tools = _tools(tmp_path)
    payload = tools.search_context(
        tools.config.knowledge_base_id, QUESTION, web=True, source_names=["docs", "other"]
    )
    assert any(hit.get("origin") == "web" for hit in payload["results"])


def test_http_and_mcp_search_the_web_alike(tmp_path: Path, wired: FakeSearch) -> None:
    tools = _tools(tmp_path)
    kb = tools.config.knowledge_base_id
    over_mcp = tools.search_context(kb, QUESTION, web=True)
    client = TestClient(create_app(config=tools.config))
    response = client.post("/search", json={"query": QUESTION, "web": True})
    assert response.status_code == 200, response.text
    over_http = response.json()

    def web_urls(payload: dict[str, Any]) -> list[str]:
        return [hit["url"] for hit in payload["results"] if hit.get("origin") == "web"]

    assert sorted(web_urls(over_http)) == sorted(web_urls(over_mcp))
    for key in ("asked", "ran", "effort", "queries"):
        assert over_http["web"][key] == over_mcp["web"][key]
    refused = client.post("/search", json={"query": QUESTION, "web": "lots"})
    assert refused.status_code in (400, 422)
    assert "web must be" in refused.text


def test_a_scoped_agentic_answer_cites_the_pages_its_search_read(
    tmp_path: Path, wired: FakeSearch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found on the hosted region: in a pooled knowledge base, whose scope is
    its own sources, an agentic answer read four pages and cited none, because
    the answer's retriever dropped every hit outside those sources, the web's
    included."""

    from pheasant.services import web_research

    kept: list[list[str]] = []
    monkeypatch.setattr(  # keeping a cited page would sync it from the network
        web_research,
        "keep_pages",
        lambda _c, urls, knowledge_base=None: kept.append(list(urls)) or {"sync": None},
    )
    tools = _tools(tmp_path, mode="agentic")
    client = TestClient(create_app(config=tools.config))
    response = client.post(
        "/assistant/chat",
        json={"question": QUESTION, "web": "agentic", "source_names": ["docs", "other"]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert wired.queries, "the answer's own search asked the web"
    cited = [c for c in body.get("citations") or [] if c.get("type") == "web_page"]
    assert cited, body.get("citations")
    assert kept, "a cited page is kept"
