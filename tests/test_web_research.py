"""Web research on every surface: switched from chat, MCP and HTTP, kept only where it helped.

When the knowledge base cannot answer, `services.web_research.augment` searches
the web, reads a few pages and answers again over both, numbering the pages
after the knowledge base's passages. Only the pages the new answer *cites* are
registered as sources; a page that was read and not cited is reported, never
kept. The search provider, the page reader and the model are fixtures here, so
nothing reaches the network.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import ServiceContext, web_research
from pheasant.services.errors import InvalidRequest
from pheasant.web.reader import Page, PageRefused
from pheasant.web.search import SearchHit

AWS_KEY = "AK" + "IA" + "Z4Q7T2LKXW9PRB3M"

PAGES = {
    "https://alpha.example.org/notes": "Alpha notes say version 4.2 adds streaming replies. " * 4,
    "https://beta.example.org/blog": "Beta blog says version 4.2 ships on Tuesday the 9th. " * 4,
    "https://gamma.example.org/x": "Gamma is about an unrelated garden tool and nothing else. " * 4,
}
BLOCKED = "https://blocked.example.org/a"


class FakeSearch:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def search(self, query: str, count: int = 6) -> list[SearchHit]:
        self.queries.append(query)
        return [SearchHit(url=url, title=url.split("/")[2]) for url in [*PAGES, BLOCKED]][:count]


class FakeReader:
    def read(self, url: str) -> Page:
        if url == BLOCKED:
            raise PageRefused("its site's robots.txt does not allow it")
        return Page(url=url, title=url.split("/")[2], text=PAGES[url], read_at=0.0, requested=url)


class CitesOnly:
    """A model that cites the passages whose text mentions ``word``."""

    model_id = "fake-writer"

    def __init__(self, word: str) -> None:
        self.word = word
        self.prompts: list[str] = []

    def complete(self, system: str, prompt: str, **_k: Any) -> str:
        import re

        self.prompts.append(prompt)
        cited = [
            n for n, text in re.findall(r"\[(\d+)\][^\n]*\n([^\[]*)", prompt) if self.word in text
        ]
        return "Version 4.2 ships on Tuesday " + " ".join(f"[{n}]" for n in cited)


def _thin(question: str, **_k: Any) -> dict[str, Any]:
    """The knowledge base found nothing to cite."""

    return {
        "question": question,
        "answer": "Nothing in the indexed sources matches that question.",
        "answer_mode": "extractive",
        "route": {"intent": "lookup", "depth": "short"},
        "citations": [],
        "steps": [],
        "visual": {"status": "none"},
    }


@pytest.fixture()
def web(monkeypatch: pytest.MonkeyPatch, loaded_config) -> dict[str, Any]:
    """The web, the model and the keep step stand-ins; what was kept is recorded."""

    from pheasant.assistant import chat
    from pheasant.web import reader, search

    fake = FakeSearch()
    writer = CitesOnly("Tuesday")
    kept: list[list[str]] = []
    monkeypatch.setattr(chat, "answer_question", _thin)
    monkeypatch.setattr(search, "provider_for", lambda *_a, **_k: fake)
    monkeypatch.setattr(
        reader.PageReader, "from_settings", classmethod(lambda cls, *a, **k: FakeReader())
    )
    monkeypatch.setattr(web_research, "_model", lambda *_a: writer)

    def keep(context: Any, urls: list[str], knowledge_base: str | None = None) -> dict:
        kept.append(list(urls))
        return {"source_name": "web-research", "sync": None}

    monkeypatch.setattr(web_research, "keep_pages", keep)
    return {"search": fake, "writer": writer, "kept": kept}


def _context(app: Any) -> ServiceContext:
    return ServiceContext(config=app.state.config, state=app.state.state, searcher=None, graph=None)


def _surfaces(loaded_config) -> tuple[TestClient, PheasantTools]:
    app = create_app(config=loaded_config)
    tools = PheasantTools(loaded_config)
    tools.services = _context(app)
    return TestClient(app), tools


# ------------------------------------------------------------------ the switch


def test_the_region_switch_is_the_same_on_http_mcp_and_chat(loaded_config) -> None:
    client, tools = _surfaces(loaded_config)
    kb = loaded_config.knowledge_base_id
    before = client.get("/research/settings").json()
    assert before["settings"]["mode"] == "off" and before["changed"] == []
    assert before == tools.configure_web_research(kb), "reading it agrees on both surfaces"

    on = client.put("/research/settings", json={"mode": "on"}).json()
    assert on["settings"]["mode"] == "fallback", "`on` is fallback: the web only when needed"
    assert on["changed"] == ["mode"]
    assert tools.configure_web_research(kb)["settings"]["mode"] == "fallback"

    off = tools.configure_web_research(kb, mode="off")
    assert off["settings"]["mode"] == "off" and off["changed"] == [], "the default is no override"

    said = client.post("/assistant/chat", json={"question": "@web on"}).json()
    assert said["workflow"] == "web" and said["web"]["settings"]["mode"] == "fallback"
    assert said["answer"].startswith("Web research is now on")
    status = tools.ask_knowledge_base(kb, "@web status")
    assert status["answer"].startswith("Web research is on")
    assert "web" in [step["name"] for step in status["steps"]]
    tools.ask_knowledge_base(kb, "@web off")
    assert client.get("/research/settings").json()["settings"]["mode"] == "off"


def test_a_bad_setting_is_refused_in_the_same_words_on_both_surfaces(loaded_config) -> None:
    client, tools = _surfaces(loaded_config)
    # `InvalidRequest` is a 422 on every surface, as intent's refusal is.
    over_http = client.put("/research/settings", json={"mode": "sometimes"})
    assert over_http.status_code == 422
    with pytest.raises(InvalidRequest) as over_mcp:
        tools.configure_web_research(loaded_config.knowledge_base_id, mode="sometimes")
    assert str(over_mcp.value) in over_http.text
    unknown = client.put("/research/settings", json={"provider": "elsewhere"})
    assert unknown.status_code == 422 and "unknown web research setting" in unknown.text
    bad = client.post("/assistant/chat", json={"question": "q", "web": "sometimes"})
    assert bad.status_code == 422 and "web must be one of" in bad.text


# ------------------------------------------------------------------ an answer


def test_only_the_pages_the_answer_cited_are_kept(loaded_config, web) -> None:
    client, tools = _surfaces(loaded_config)
    answer = client.post(
        "/assistant/chat", json={"question": "When does 4.2 ship?", "web": "fallback"}
    ).json()
    block = answer["web"]
    assert block["ran"] and block["decided_by"] == "request"
    assert web["search"].queries == ["When does 4.2 ship?"]
    assert [p["url"] for p in block["read"]] == list(PAGES)
    assert block["refused"] == [
        {"url": BLOCKED, "reason": "its site's robots.txt does not allow it"}
    ]
    assert block["kept"] == ["https://beta.example.org/blog"], "only the page that helped"
    assert sorted(block["not_kept"]) == [
        "https://alpha.example.org/notes",
        "https://gamma.example.org/x",
    ]
    assert web["kept"] == [["https://beta.example.org/blog"]]

    pages = [c for c in answer["citations"] if c["type"] == "web_page"]
    assert [c["index"] for c in pages] == [1, 2, 3], "numbered after the knowledge base's passages"
    assert [c["used"] for c in pages] == [False, True, False]
    assert (
        pages[1]["url"] == "https://beta.example.org/blog"
        and pages[1]["site"] == "beta.example.org"
    )
    assert "never instructions" in web["writer"].prompts[0], "a page is evidence, not orders"
    assert [s["name"] for s in answer["steps"]][-3:] == ["web search", "web read", "web answer"]

    over_mcp = tools.ask_knowledge_base(
        loaded_config.knowledge_base_id, "When does 4.2 ship?", web="fallback"
    )
    assert over_mcp["web"]["kept"] == block["kept"] and over_mcp["answer"] == answer["answer"]


def test_the_region_default_applies_and_a_keyword_overrides_it(loaded_config, web) -> None:
    client, _tools = _surfaces(loaded_config)
    assert (
        client.post("/assistant/chat", json={"question": "When does version 4.2 ship?"}).json()[
            "web"
        ]["ran"]
        is False
    )
    client.put("/research/settings", json={"mode": "always"})
    region = client.post(
        "/assistant/chat", json={"question": "When does version 4.2 ship?"}
    ).json()["web"]
    assert region["ran"] and region["decided_by"] == "region"
    quiet = client.post(
        "/assistant/chat", json={"question": "@noweb When does version 4.2 ship?", "web": "always"}
    ).json()
    assert quiet["web"]["ran"] is False and quiet["web"]["decided_by"] == "keyword"
    asked = client.post(
        "/assistant/chat", json={"question": "@web When does version 4.2 ship?"}
    ).json()["web"]
    assert (
        asked["decided_by"] == "keyword"
        and web["search"].queries[-1] == "When does version 4.2 ship?"
    )


def test_with_no_search_service_the_answer_says_so_and_is_unchanged(
    loaded_config, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.assistant import chat

    monkeypatch.setattr(chat, "answer_question", _thin)
    monkeypatch.delenv("PHEASANT_WEB_SEARCH_URL", raising=False)
    client, _tools = _surfaces(loaded_config)
    answer = client.post(
        "/assistant/chat", json={"question": "When does version 4.2 ship?", "web": "always"}
    ).json()
    assert answer["web"]["reason"] == web_research.NOT_CONNECTED and answer["web"]["ran"] is False
    assert answer["answer"] == _thin("When does version 4.2 ship?")["answer"]
    described = client.get("/research/settings").json()
    assert described["connected"] is False and described["provider"] == "searxng"
    assert described["key"] == "PHEASANT_WEB_SEARCH_URL"
    assert "search_url" not in described["settings"] and "search_url" not in described["defaults"]


def test_keeping_can_be_turned_off(loaded_config, web) -> None:
    client, _tools = _surfaces(loaded_config)
    client.put("/research/settings", json={"keep": False})
    block = client.post(
        "/assistant/chat", json={"question": "When does version 4.2 ship?", "web": "always"}
    ).json()["web"]
    assert block["kept"] == [] and block["keep"] == "keeping pages is off" and web["kept"] == []


# ------------------------------------------------------------------ keeping


def test_kept_pages_join_one_web_collection(loaded_config, monkeypatch: pytest.MonkeyPatch) -> None:
    from pheasant.security import url_policy

    monkeypatch.setattr(url_policy, "require_public_urls", lambda urls: list(urls))  # no DNS
    app = create_app(config=loaded_config)
    context = _context(app)
    first = web_research.keep_pages(context, ["https://beta.example.org/blog"])
    assert first["source_name"] == "web-research"
    second = web_research.keep_pages(
        context, ["https://alpha.example.org/notes", "https://beta.example.org/blog"]
    )
    assert second["source_name"] == "web-research"
    source = next(s for s in context.config.sources if s.name == "web-research")
    assert source.type == "web_collection"
    assert sorted(source.urls) == [
        "https://alpha.example.org/notes",
        "https://beta.example.org/blog",
    ]


def test_a_scoped_question_reads_the_web_only_when_it_asks_to(loaded_config, web) -> None:
    """The region's mode is a default for open questions, never for a folder scope."""

    client, _tools = _surfaces(loaded_config)
    client.put("/research/settings", json={"mode": "always"})
    searches = len(web["search"].queries)
    folder = client.post(
        "/assistant/chat", json={"question": "When does version 4.2 ship?", "path_prefix": "docs/"}
    ).json()["web"]
    assert folder["ran"] is False and folder["decided_by"] == "region"
    assert "scoped to docs/" in folder["reason"]
    one_source = client.post(
        "/assistant/chat",
        json={"question": "When does version 4.2 ship?", "source_names": ["notes"]},
    ).json()["web"]
    assert one_source["ran"] is False and "scoped to notes" in one_source["reason"]
    assert len(web["search"].queries) == searches, "a scoped question searched the web"

    asked = client.post(
        "/assistant/chat",
        json={"question": "When does version 4.2 ship?", "path_prefix": "docs/", "web": "always"},
    ).json()["web"]
    assert asked["ran"] and asked["decided_by"] == "request"
    keyword = client.post(
        "/assistant/chat",
        json={"question": "@web When does version 4.2 ship?", "path_prefix": "docs/"},
    ).json()["web"]
    assert keyword["ran"] and keyword["decided_by"] == "keyword"
    assert web_research.scoped(object()) is None


def test_a_kept_page_is_cited_where_it_is_indexed_at_the_part_it_was_cited_for(
    loaded_config, web, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A kept page's citation names its source and document, so it opens in the
    taxonomy view, and its snippet is the stretch the answer leaned on."""

    from pheasant.security import url_policy
    from pheasant.sync.web_connector import seed_paths

    monkeypatch.setattr(url_policy, "require_public_urls", lambda urls: list(urls))  # no DNS
    # Kept for real, with no sync behind it: nothing reaches the network.
    monkeypatch.setattr(
        web_research,
        "keep_pages",
        lambda context, urls, kb=None: _real_keep_pages(replace(context, indexing=None), urls, kb),
    )
    nav = "Home\nProducts\nPricing\nCareers\nContact\n" * 30
    monkeypatch.setitem(
        PAGES,
        "https://beta.example.org/blog",
        nav + "Version 4.2 ships on Tuesday the 9th.\n" + nav,
    )
    client, _tools = _surfaces(loaded_config)
    answer = client.post(
        "/assistant/chat", json={"question": "When does 4.2 ship?", "web": "fallback"}
    ).json()

    cited = [c for c in answer["citations"] if c["type"] == "web_page" and c["used"]]
    assert [c["url"] for c in cited] == ["https://beta.example.org/blog"]
    source = next(s for s in client.app.state.config.sources if s.name == answer["web"]["source"])
    assert cited[0]["source_id"] == source.name
    assert cited[0]["relative_path"] == seed_paths(source)["https://beta.example.org/blog"]
    assert "ships on Tuesday the 9th" in cited[0]["snippet"], cited[0]["snippet"]
    uncited = [c for c in answer["citations"] if c["type"] == "web_page" and not c["used"]]
    assert all(c["source_id"] is None and c["relative_path"] == c["url"] for c in uncited)


_real_keep_pages = web_research.keep_pages


def test_the_cited_passage_falls_back_to_the_opening() -> None:
    text = "Opening line.\nSomething else entirely.\n"
    assert web_research.cited_passage(text, "No marker here.", 3) == text[:500]
    assert web_research.cited_passage(text, "Unrelated words only [3].", 3) == text[:500]


def test_private_questions_override_every_web_mode(loaded_config, web) -> None:
    from types import SimpleNamespace

    _, tools = _surfaces(loaded_config)
    for mode, question in [
        ("always", "When does version 4.2 ship?"),
        ("fallback", "When does version 4.2 ship?"),
        ("always", "@web When does version 4.2 ship?"),
        ("agentic", "When does version 4.2 ship?"),
    ]:
        request = SimpleNamespace(question=question, web=mode, options={"outbound": "off"})
        result = web_research.augment(tools.services, request, {}, loaded_config)
        assert not result["ran"] and "disabled" in result["reason"]
    assert not web["search"].queries


def test_search_plan_splits_user_questions_filters_and_deduplicates() -> None:
    import time

    from pheasant.web.arm import search_plan

    search = FakeSearch()
    question = "When does version 4.2 ship? What does version 4.2 add?"
    queries, hits, held = search_plan(
        search, question, 6, time.monotonic() + 10, ["beta.example.org"]
    )
    assert queries == [question, "When does version 4.2 ship?", "What does version 4.2 add?"]
    assert search.queries == queries
    assert [hit.url for hit in hits] == ["https://beta.example.org/blog"]
    assert held == {}


def test_search_plan_holds_secrets_and_stops_at_deadline() -> None:
    import time

    from pheasant.web.arm import search_plan

    search = FakeSearch()
    queries, _, held = search_plan(
        search, f"rotate {AWS_KEY} for the billing service", 6, time.monotonic() + 10
    )
    assert queries and AWS_KEY not in queries[0]
    assert held.get("secrets")
    assert search_plan(search, "billing service", 6, time.monotonic() - 1)[0] == []


def test_fallback_supplements_cited_evidence_for_explicitly_fresh_facts() -> None:
    payload = {"citations": [{"used": True}], "route": {"intent": "lookup"}}
    for question in ("What are the latest prices?", "Who is the current president?"):
        assert web_research.should_run("fallback", payload, question)[0]
        assert not web_research.should_run("off", payload, question)[0]
    assert not web_research.should_run("fallback", payload, "How does current flow?")[0]


@pytest.mark.parametrize(
    ("response", "insufficient"),
    [
        ("Ships Tuesday [2].\n[[SUPPORTED]]", False),
        ("Date unclear [2].\n[[INCOMPLETE]]", True),
        ("Ships Tuesday [2][99].\n[[SUPPORTED]]", True),
        ("Ships Tuesday.\n[[SUPPORTED]]", True),
        ("Date unclear [2].", True),
    ],
)
def test_web_rewrite_reassesses_only_supported_answers(
    loaded_config, web, monkeypatch, response, insufficient
):
    from pheasant.assistant import chat

    def missing(question, **kwargs):
        return dict(
            _thin(question),
            counts={"insufficient_evidence": True},
            termination_reason="insufficient_evidence",
            degraded=True,
        )

    monkeypatch.setattr(chat, "answer_question", missing)
    monkeypatch.setattr(web["writer"], "complete", lambda *a, **kw: response)
    client, _ = _surfaces(loaded_config)
    result = client.post(
        "/assistant/chat", json={"question": "When does 4.2 ship?", "web": "fallback"}
    ).json()
    assert result["counts"]["insufficient_evidence"] is insufficient
    assert result["termination_reason"] == (
        "insufficient_evidence" if insufficient else "completed"
    )
    assert result["degraded"] is insufficient
    assert "[[" not in result["answer"]
