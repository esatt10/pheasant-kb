from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import search_providers, web_research
from pheasant.web import reader
from pheasant.web.arm import WebArm
from pheasant.web.exa import page_of
from pheasant.web.reader import Page
from pheasant.web.search import SearchHit
from tests.fake_exa import FakeExa
from tests.test_exa_provider_chain import FakeSearx, _home, fake, searx, tools

__all__ = ["fake", "searx", "tools"]

EXA_URLS = {
    "https://a.example.com/one",
    "https://a.example.com/two",
    "https://a.example.com/two?utm_source=x",
    "https://b.example.org/three",
}


class GuardedReader:
    def __init__(self) -> None:
        self.urls: list[str] = []

    def read(self, url: str) -> Page:
        self.urls.append(url)
        return Page(url=url, title="read", text="Fetched page text.", read_at=0.0, requested=url)


def _augment(
    tools: PheasantTools, kb: str, monkeypatch: pytest.MonkeyPatch, guarded: GuardedReader
) -> tuple[dict[str, Any], list[Any]]:
    kept: list[Any] = []
    monkeypatch.setattr(
        reader.PageReader, "from_settings", classmethod(lambda cls, *a, **k: guarded)
    )
    monkeypatch.setattr(web_research, "_model", lambda *_a: None)

    def keep(_context: Any, urls: list[str], _kb: Any) -> dict[str, Any]:
        kept.append(list(urls))
        return {"source_name": None}

    monkeypatch.setattr(web_research, "keep_pages", keep)
    request = SimpleNamespace(
        question="Alpha first Beta Gamma body text", web=None, options={}, knowledge_base=kb
    )
    payload: dict[str, Any] = {"question": request.question, "citations": [], "steps": []}
    web_research.augment(tools.services, request, payload, tools.config)
    return payload, kept


def test_page_of_turns_a_passage_into_a_page_and_skips_bare_hits() -> None:
    page = page_of(SearchHit(url="https://x.example.com/a", title="A", passage="Alpha."))
    assert page is not None and page.text == "Alpha." and page.requested == "exa"
    assert page_of(SearchHit(url="https://x.example.com/b", title="B")) is None


def test_a_fallback_answer_with_exa_passages_reads_no_page(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["exa"], mode="always", keep=True)
    guarded = GuardedReader()
    payload, kept = _augment(tools, kb, monkeypatch, guarded)
    assert not set(guarded.urls) & EXA_URLS
    block = payload["web"]
    assert block["read"] and all(r["via"] == "exa" for r in block["read"])
    web = [c for c in payload["citations"] if c.get("type") == "web_page"]
    assert web and {c["url"] for c in web} <= EXA_URLS
    used = [c["url"] for c in web if c.get("used")]
    if used:
        assert kept == [used]


def test_with_passages_off_the_reader_reads_each_page(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["exa"], mode="always", exa_passages=False)
    guarded = GuardedReader()
    payload, _ = _augment(tools, kb, monkeypatch, guarded)
    assert set(guarded.urls) & EXA_URLS
    assert all(r["via"] == "reader" for r in payload["web"]["read"])
    assert "contents" not in fake.requests[0]["body"]


def test_an_agentic_answer_cites_exa_passages_without_a_page_fetch(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["exa", "searxng"])
    guarded = GuardedReader()
    arm = WebArm(
        provider=search_providers.provider_chain(tools.services, kb, "agentic"),
        reader=guarded,
        question="Alpha Beta Gamma",
    )
    hits, _ = arm.run("Alpha Beta Gamma", 5)
    assert not guarded.urls
    assert hits and all(h["type"] == "web_page" for h in hits)
    assert {h["url"] for h in hits} <= EXA_URLS
    assert any("Alpha" in h["chunks"][0]["text_preview"] for h in hits)
    report = arm.report()
    assert all(r["via"] == "exa" for r in report["read"])
    assert report["providers"] == ["exa"] and report["fallbacks"] == []
    assert any("from Exa excerpts" in s.get("detail", "") for s in report["steps"])


def test_the_arm_report_names_the_provider_and_the_fallback(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["exa", "searxng"])
    fake.fail("search", 402, times=10)
    arm = WebArm(
        provider=search_providers.provider_chain(tools.services, kb, "agentic"),
        reader=GuardedReader(),
        question="Alpha Beta Gamma",
    )
    arm.run("Alpha Beta Gamma", 5)
    report = arm.report()
    assert report["providers"] == ["searxng"]
    assert [f["provider"] for f in report["fallbacks"]] == ["exa"]
    assert "402" in report["fallbacks"][0]["reason"]
    assert report["searches"][0]["provider"] == "searxng"
