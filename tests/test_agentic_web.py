"""Agentic web search, and the limits that keep one request from swamping a region.

``assistant.web.mode: agentic`` puts the web inside the answer's search loop:
:class:`pheasant.web.arm.WebArm` is asked by every search the loop makes,
beside the live sources (:class:`pheasant.federation.outside.OutsideQuery`).
Every outside call goes through :mod:`pheasant.outbound` (a breaker per
destination, a per-answer budget, a per-destination and per-process cap) and
:mod:`pheasant.security.egress` (what may leave the region, in what words).

These are offline chaos tests: the search service, the page reader and the
failures are fixtures, so nothing reaches the network, and every bound is
asserted by what was *called*, never by a stopwatch alone.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant import outbound
from pheasant.api.app import create_app
from pheasant.federation.outside import OutsideQuery, interleave
from pheasant.security import egress
from pheasant.services import ServiceContext, agentic_web, web_research
from pheasant.web.arm import WebArm, best_passage
from pheasant.web.reader import Page, PageRefused
from pheasant.web.search import SearchHit, SearchUnavailable

AWS_KEY = "AK" + "IA" + "Z4Q7T2LKXW9PRB3M"

PAGES = {
    "https://alpha.example.org/notes": (
        "Navigation home about contact.\n\n"
        "Release notes: version 4.2 adds streaming replies to the pheasant client.\n\n"
        "Footer links."
    ),
    "https://beta.example.org/blog": "Beta blog says version 4.2 ships on Tuesday the 9th.",
    "https://gamma.example.org/x": "Gamma is about an unrelated garden tool.",
}


class FakeSearch:
    def __init__(self, urls: list[str] | None = None, fail: BaseException | None = None) -> None:
        self.urls = urls or list(PAGES)
        self.fail = fail
        self.queries: list[str] = []
        self.lock = threading.Lock()

    def search(self, query: str, count: int = 6, *, time_range: str | None = None):
        with self.lock:
            self.queries.append(query)
        if self.fail is not None:
            raise self.fail
        return [SearchHit(url=url, title=url.split("/")[2]) for url in self.urls][:count]


class FakeReader:
    def __init__(self, delay: float = 0.0, refuse: set[str] | None = None) -> None:
        self.delay = delay
        self.refuse = refuse or set()
        self.reads: list[str] = []

    def read(self, url: str) -> Page:
        self.reads.append(url)
        if url in self.refuse:
            raise PageRefused("its site's robots.txt does not allow it")
        if self.delay:
            time.sleep(self.delay)
        return Page(url=url, title=url.split("/")[2], text=PAGES[url], read_at=0.0, requested=url)


def _arm(**kwargs: Any) -> WebArm:
    defaults: dict[str, Any] = {
        "provider": FakeSearch(),
        "reader": FakeReader(),
        "question": "what does version 4.2 of the pheasant client add",
        "effort": "medium",
        "timeout": 2.0,
        "total_seconds": 10.0,
    }
    defaults.update(kwargs)
    return WebArm(**defaults)


# -------------------------------------------------------------- the breaker


def test_a_failing_destination_opens_its_breaker_and_stops_being_called() -> None:
    calls = []

    def down(_seconds: float) -> None:
        calls.append(1)
        raise TimeoutError("no answer")

    gate = outbound.Gate()
    for _ in range(outbound.FAILURES_TO_OPEN):
        with pytest.raises(TimeoutError):
            gate.call("example", down, timeout=1.0, retries=0)
    with pytest.raises(outbound.OutboundRefused) as refused:
        gate.call("example", down, timeout=1.0, retries=0)
    assert refused.value.reason == "circuit_open"
    assert len(calls) == outbound.FAILURES_TO_OPEN  # the refused call never ran
    assert gate.open_destinations() == ["example"]


def test_a_cooled_breaker_lets_one_probe_through_and_a_failed_probe_waits_longer() -> None:
    gate = outbound.Gate()
    breaker = gate.breaker("example")
    for _ in range(outbound.FAILURES_TO_OPEN):
        breaker.failed()
    breaker.opened_at -= outbound.COOL_OFF_SECONDS  # cooled off
    assert breaker.admit() is True  # the probe
    assert breaker.admit() is False  # only one at a time
    breaker.failed()
    assert breaker.state() == "open"
    assert breaker.cool_off == outbound.COOL_OFF_SECONDS * 2
    breaker.opened_at -= breaker.cool_off
    assert gate.call("example", lambda _s: "up", timeout=1.0) == "up"
    assert breaker.state() == "closed" and breaker.cool_off == outbound.COOL_OFF_SECONDS


def test_a_callers_own_refusal_is_not_counted_against_the_destination() -> None:
    gate = outbound.Gate()

    def refuse(_seconds: float) -> None:
        raise ValueError("bad request of ours")

    for _ in range(outbound.FAILURES_TO_OPEN + 2):
        with pytest.raises(ValueError):
            gate.call("example", refuse, timeout=1.0)
    assert gate.breaker("example").state() == "closed"


def test_a_transient_failure_is_retried_once_then_given_up() -> None:
    attempts = []

    def flaky(_seconds: float) -> str:
        attempts.append(1)
        if len(attempts) == 1:
            raise outbound.Transient("busy", retry_after=0.0)
        return "ok"

    assert outbound.Gate().call("example", flaky, timeout=1.0, sleep=lambda _s: None) == "ok"
    assert len(attempts) == 2


def test_an_answers_budget_bounds_its_calls_and_its_time() -> None:
    gate = outbound.Gate()
    with outbound.budget(calls=2, seconds=10.0) as spent:
        gate.call("a", lambda _s: 1, timeout=1.0)
        gate.call("b", lambda _s: 2, timeout=1.0)
        with pytest.raises(outbound.OutboundRefused) as refused:
            gate.call("c", lambda _s: 3, timeout=1.0)
    assert refused.value.reason == "budget"
    assert spent.as_dict()["refused"] == {"budget": 1}
    with outbound.budget(calls=5, seconds=0.0):
        with pytest.raises(outbound.OutboundRefused) as late:
            gate.call("a", lambda _s: 1, timeout=1.0)
    assert late.value.reason == "deadline"


def test_one_destination_cannot_take_every_slot() -> None:
    gate = outbound.Gate()
    entered, release = threading.Event(), threading.Event()

    def hold(_seconds: float) -> None:
        entered.set()
        release.wait(5)

    worker = threading.Thread(
        target=gate.call, args=("slow", hold), kwargs={"timeout": 5, "cap": 1}
    )
    worker.start()
    assert entered.wait(5)
    try:
        with pytest.raises(outbound.OutboundRefused) as busy:
            gate.call("slow", lambda _s: None, timeout=1.0, cap=1)
        assert busy.value.reason == "busy"
        assert gate.call("other", lambda _s: "free", timeout=1.0, cap=1) == "free"
    finally:
        release.set()
        worker.join(5)


# ------------------------------------------------------------------ egress


def test_a_secret_never_leaves_the_region_and_a_private_question_sends_nothing() -> None:
    decision = egress.check(f"rotate {AWS_KEY} for the billing service", destination="web.search")
    assert decision.allowed and "AKIA" not in decision.query
    assert decision.held == {"secrets": 1}
    assert egress.check("anything", destination="web.search", outbound=False).reason == "private"
    assert not egress.check("", destination="web.search").allowed


def test_words_the_asker_never_wrote_are_held_back_from_a_public_search() -> None:
    allowed = egress.terms_from(["what changed in the pheasant client"])
    decision = egress.check(
        "pheasant client Project Kestrel acquisition 2026",
        destination="web.search",
        allowed_terms=allowed,
    )
    assert decision.query == "pheasant client 2026"
    assert decision.held == {"unrelated": 3}
    # A live source is the region's own: only secrets are cut, nothing else.
    live = egress.check("Project Kestrel acquisition", destination="live:x", public=False)
    assert live.query == "Project Kestrel acquisition" and not live.held


# ---------------------------------------------------------------- the web arm


def test_the_web_arm_returns_cited_passages_from_pages_it_read() -> None:
    arm = _arm()
    hits, _report = arm.run("version 4.2 pheasant client", 5)
    assert [h["url"] for h in hits] == list(PAGES)
    first = hits[0]
    assert first["origin"] == "web" and first["type"] == "web_page" and first["stored"] is False
    assert "streaming replies" in first["chunks"][0]["text_preview"]
    assert first["site"] == "alpha.example.org"
    report = arm.report()
    assert report["queries"] == ["version 4.2 pheasant client"]
    assert len(report["read"]) == 3 and report["degraded"] == []


def test_a_repeated_query_is_searched_once_and_searches_stop_at_the_effort() -> None:
    search = FakeSearch()
    arm = _arm(provider=search, effort="low")
    arm.run("version 4.2 pheasant client", 5)
    arm.run("Version 4.2   pheasant client", 5)
    hits, _ = arm.run("pheasant client release", 5)
    assert search.queries == ["version 4.2 pheasant client"]
    assert hits == []
    assert any("budget" in step["detail"] for step in arm.report()["steps"])


def test_a_search_service_that_is_down_degrades_the_answer_and_then_is_left_alone() -> None:
    search = FakeSearch(fail=SearchUnavailable("web search failed: timed out"))
    for question in ("pheasant one", "pheasant two", "pheasant three", "pheasant four"):
        arm = _arm(provider=search, question=question)
        hits, _ = arm.run(question, 5)
        assert hits == []
        assert arm.report()["degraded"]
    # Three failed answers (each retried once) opened the breaker; the fourth
    # answer asked nothing.
    assert len(search.queries) <= outbound.FAILURES_TO_OPEN * 2
    assert "web.search" in outbound.GATE.open_destinations()


def test_a_slow_site_cannot_hold_an_answer_past_its_budget() -> None:
    arm = _arm(reader=FakeReader(delay=3.0), total_seconds=0.6, timeout=5.0)
    started = time.monotonic()
    hits, _ = arm.run("version 4.2 pheasant client", 5)
    assert time.monotonic() - started < 2.0
    assert hits == []
    assert {r["reason"] for r in arm.report()["refused"]} == {"not read in time"}


def test_a_refused_page_is_reported_and_the_rest_are_read() -> None:
    arm = _arm(reader=FakeReader(refuse={"https://beta.example.org/blog"}))
    hits, _ = arm.run("version 4.2 pheasant client", 5)
    assert "https://beta.example.org/blog" not in {h["url"] for h in hits}
    assert arm.report()["refused"][0]["url"] == "https://beta.example.org/blog"


def test_domains_keep_the_search_to_named_sites() -> None:
    arm = _arm(domains=["beta.example.org"])
    hits, _ = arm.run("version 4.2 pheasant client", 5)
    assert [h["site"] for h in hits] == ["beta.example.org"]


def test_the_best_passage_is_the_part_of_the_page_the_question_is_about() -> None:
    text = PAGES["https://alpha.example.org/notes"]
    passage = best_passage(text, {"streaming", "replies"}, limit=80)
    assert "streaming replies" in passage


# ------------------------------------------------------------ one outside arm


class FakeLive:
    local = True
    names = ["tickets"]
    calls: list[dict[str, Any]] = []

    def run(self, query: str, max_results: int):
        return [{"node_id": "live:1", "origin": "live"}, {"node_id": "live:2"}], [{"name": "x"}]

    def summary(self) -> dict[str, Any]:
        return {"sources": [{"name": "tickets"}], "local": True, "calls": []}


def test_live_sources_and_the_web_are_asked_together_and_merged_by_rank() -> None:
    query = OutsideQuery(FakeLive(), _arm())
    hits, report = query.run("version 4.2 pheasant client", 5)
    assert [h.get("origin") for h in hits[:2]] == ["live", "web"]
    assert [h["rank"] for h in hits] == list(range(1, len(hits) + 1))
    assert report == [{"name": "x"}]
    assert OutsideQuery(None, _arm()).summary() is None  # web alone: no live block
    assert interleave([], []) == []


# ------------------------------------------------------------- the operation


@pytest.fixture()
def wired(monkeypatch: pytest.MonkeyPatch, loaded_config) -> dict[str, Any]:
    from pheasant.web import reader, search

    fake = FakeSearch()
    monkeypatch.setattr(search, "provider_for", lambda *_a, **_k: fake)
    monkeypatch.setattr(
        reader.PageReader, "from_settings", classmethod(lambda cls, *a, **k: FakeReader())
    )
    kept: list[list[str]] = []

    def keep(context: Any, urls: list[str], knowledge_base: str | None = None) -> dict:
        kept.append(list(urls))
        return {"source_name": "web-research", "sync": None}

    monkeypatch.setattr(web_research, "keep_pages", keep)
    app = create_app(config=loaded_config)
    context = ServiceContext(
        config=app.state.config, state=app.state.state, searcher=None, graph=None
    )
    return {"app": app, "context": context, "search": fake, "kept": kept}


def _request(**fields: Any) -> SimpleNamespace:
    base = {
        "question": "what does version 4.2 of the pheasant client add",
        "web": None,
        "options": {},
        "history": [],
        "knowledge_base": None,
        "path_prefix": None,
        "source_name": None,
        "source_names": None,
        "source_types": None,
    }
    base.update(fields)
    return SimpleNamespace(**base)


def test_only_an_agentic_answer_gets_a_web_arm(wired: dict[str, Any]) -> None:
    context = wired["context"]
    live = FakeLive()
    assert agentic_web.attach(context, _request(), "q", live) is live  # region: off
    assert agentic_web.attach(context, _request(web="fallback"), "q", None) is None
    outside = agentic_web.attach(context, _request(web="agentic"), "q", live)
    assert isinstance(outside, OutsideQuery) and outside.live is live
    tuned = agentic_web.attach(
        context,
        _request(web="agentic", options={"web_effort": "high", "web_recency": "week"}),
        "q",
        None,
    )
    assert tuned.web.effort == "high" and tuned.web.recency == "week"
    # A private question sends nothing outside: no web, and no live source either.
    private = _request(web="agentic", options={"outbound": "off"})
    assert agentic_web.attach(context, private, "q", live) is None


def test_an_agentic_answer_reports_its_research_and_keeps_only_cited_pages(
    wired: dict[str, Any],
) -> None:
    context = wired["context"]
    request = _request(web="agentic")
    outside = agentic_web.attach(context, request, request.question, None)
    hits, _ = outside.run("version 4.2 pheasant client", 5)
    payload: dict[str, Any] = {
        "answer": "It adds streaming replies [1].",
        "citations": [
            {"index": 1, "type": "web_page", "url": hits[0]["url"], "used": True},
            {"index": 2, "type": "web_page", "url": hits[1]["url"], "used": False},
        ],
        "steps": [{"name": "search", "detail": "hybrid", "duration_seconds": 0.2}],
    }
    block = web_research.augment(context, request, payload, None, outside=outside)
    assert block["mode"] == "agentic" and block["ran"] is True
    assert block["queries"] == ["version 4.2 pheasant client"]
    assert wired["kept"] == [[hits[0]["url"]]]  # cited and used, nothing else
    plan = payload["research_plan"]
    assert plan["web"]["searches"] == 1 and plan["web"]["pages_read"] == 3
    assert plan["steps"][0]["seconds"] == 0.2
    assert {step["name"] for step in plan["outside"]} == {"web search", "web read"}
    assert "live" not in payload


def test_an_agentic_answer_over_http_cites_the_web_from_inside_its_search(
    wired: dict[str, Any],
) -> None:
    client = TestClient(wired["app"])
    response = client.post(
        "/assistant/chat",
        json={"question": "what does version 4.2 of the pheasant client add", "web": "agentic"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["web"]["mode"] == "agentic"
    assert wired["search"].queries, "the answer's own search asked the web"
    assert "research_plan" in body


def test_blocked_web_search_is_not_reported_as_completed(wired: dict[str, Any]) -> None:
    context = wired["context"]
    request = _request(web="agentic")
    outside = agentic_web.attach(context, request, request.question, None)
    outside.web.allowed = set()
    outside.run("unrelated withheld terms", 5)
    assert not wired["search"].queries
    block = agentic_web.finish(context, request, {}, {}, outside, None, lambda *a: None)
    assert block["ran"] is False
    assert "no search completed" in block["reason"]
    assert agentic_web.search_block(outside, {})["ran"] is False


def test_explicit_web_generation_retrieves_before_writing(wired):
    question = "Generate a Kubernetes manifest for nginx"
    context = wired["context"]
    request = _request(web="always", question=question)
    assert agentic_web.attach(context, request, question, None).web
    request.options["outbound"] = "off"
    assert agentic_web.attach(context, request, question, None) is None
    request.options.clear()
    request.web = "off"
    assert agentic_web.attach(context, request, question, None) is None


def test_research_queries_use_the_topic_and_obey_effort_and_recency():
    from pheasant.web.arm import planned_queries, search_plan

    assert planned_queries("Draft a research report on solar fuel cells") == ["solar fuel cells"]
    sent = []

    class OneSearch:
        def search(self, text, count, *, time_range=None):
            sent.append((text, time_range))
            return []

    search_plan(
        OneSearch(),
        "How do cells work? What is their cost?",
        6,
        time.monotonic() + 8,
        recency="month",
        effort="low",
    )
    assert sent == [("How do cells work? What is their cost?", "month")]


def test_effort_cannot_expand_the_configured_page_budget():
    settings = SimpleNamespace(effort="medium", max_pages=4)
    assert agentic_web.page_limit(settings, {"web_effort": "low"}) == 2
    assert agentic_web.page_limit(settings, {"web_effort": "high"}) == 4
    settings.max_pages = 1
    assert agentic_web.page_limit(settings, {}) == 1
