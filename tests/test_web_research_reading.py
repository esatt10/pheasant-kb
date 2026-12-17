"""Web research's primitives, and the words that switch it, with no network.

`pheasant.web.search` turns a question into result URLs and `pheasant.web.reader`
reads one page the way a polite crawler does: public addresses only (each
redirect checked again), robots.txt obeyed, bounded. Both take the one HTTP
call as an injected ``getter``, so every case here is a fixture.
"""

from __future__ import annotations

import json

import pytest

from pheasant.assistant import keywords
from pheasant.assistant.web_switch_answer import render
from pheasant.config.assistant_web import AssistantWebSettings
from pheasant.services import web_research
from pheasant.services.errors import InvalidRequest
from pheasant.web.reader import PageReader, PageRefused
from pheasant.web.search import (
    SearchUnavailable,
    SearxngSearch,
    parse_searxng,
    provider_for,
    search_endpoint,
)

ARTICLE = (
    b"<html><head><title>Release notes &amp; changes</title></head><body><main>"
    + b"<p>Version 4.2 adds streaming replies and a smaller memory footprint. </p>" * 4
    + b"</main></body></html>"
)


class Web:
    """A getter over a dict of ``url -> (status, headers, body)``; records every call."""

    def __init__(self, pages: dict[str, tuple[int, dict, bytes]]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url: str, headers: dict, timeout: float) -> tuple[int, dict, bytes]:
        self.calls.append((url, dict(headers)))
        if url not in self.pages:
            return 404, {}, b""
        return self.pages[url]


def _html(body: bytes = ARTICLE) -> tuple[int, dict, bytes]:
    return 200, {"Content-Type": "text/html; charset=utf-8"}, body


def reader(web: Web) -> PageReader:
    return PageReader.from_settings(AssistantWebSettings(), getter=web)


# --------------------------------------------------------------------- reader


def test_a_page_is_read_as_text_with_its_title_and_site() -> None:
    web = Web({"https://docs.example.org/notes": _html()})
    page = reader(web).read("https://docs.example.org/notes")
    assert page.title == "Release notes & changes"
    assert page.site == "docs.example.org"
    assert "streaming replies" in page.text and "<p>" not in page.text
    assert web.calls[0][0] == "https://docs.example.org/robots.txt", "robots.txt is asked first"
    assert web.calls[1][1]["User-Agent"] == "PheasantResearch/1.0"


def test_robots_txt_is_obeyed_and_read_once_per_site() -> None:
    robots = b"User-agent: *\nDisallow: /private\n"
    web = Web(
        {
            "https://example.org/robots.txt": (200, {}, robots),
            "https://example.org/open": _html(),
            "https://example.org/private/a": _html(),
        }
    )
    pages = reader(web)
    assert pages.read("https://example.org/open").url == "https://example.org/open"
    with pytest.raises(PageRefused, match="robots.txt"):
        pages.read("https://example.org/private/a")
    assert [url for url, _ in web.calls].count("https://example.org/robots.txt") == 1
    assert "https://example.org/private/a" not in [url for url, _ in web.calls]


def test_an_unreachable_robots_txt_means_stay_out_and_a_missing_one_means_no_rules() -> None:
    web = Web(
        {
            "https://busy.example.org/robots.txt": (503, {}, b""),
            "https://busy.example.org/a": _html(),
        }
    )
    with pytest.raises(PageRefused, match="robots.txt"):
        reader(web).read("https://busy.example.org/a")
    open_site = Web({"https://open.example.org/a": _html()})  # robots.txt is a 404
    assert reader(open_site).read("https://open.example.org/a").text


@pytest.mark.parametrize(
    "address",
    [
        "http://10.0.0.5/admin",
        "http://localhost/",
        "file:///etc/passwd",
        "https://example.org:8443/x",
    ],
)
def test_only_public_web_addresses_are_read(address: str) -> None:
    web = Web({})
    with pytest.raises(PageRefused, match="public"):
        reader(web).read(address)
    assert web.calls == [], "a refused address is never requested"


def test_each_redirect_is_checked_again() -> None:
    web = Web(
        {
            "https://example.org/a": (302, {"Location": "https://example.com/b"}, b""),
            "https://example.com/b": _html(),
            "https://example.org/inside": (301, {"Location": "http://169.254.169.254/latest"}, b""),
        }
    )
    pages = reader(web)
    page = pages.read("https://example.org/a")
    assert page.url == "https://example.com/b" and page.requested == "https://example.org/a"
    with pytest.raises(PageRefused, match="not public"):
        pages.read("https://example.org/inside")
    assert "http://169.254.169.254/latest" not in [url for url, _ in web.calls]


def test_a_page_that_is_not_a_web_page_too_large_or_empty_is_refused() -> None:
    web = Web(
        {
            "https://example.org/file.zip": (200, {"Content-Type": "application/zip"}, b"PK"),
            "https://example.org/huge": _html(b"<p>" + b"x" * 3_000_000 + b"</p>"),
            "https://example.org/empty": _html(b"<html><body><p>Hi</p></body></html>"),
            "https://example.org/gone": (410, {}, b""),
        }
    )
    pages = reader(web)
    for url, reason in (
        ("https://example.org/file.zip", "not a web page"),
        ("https://example.org/huge", "larger than"),
        ("https://example.org/empty", "almost no text"),
        ("https://example.org/gone", "HTTP 410"),
    ):
        with pytest.raises(PageRefused, match=reason):
            pages.read(url)


def test_the_kept_text_is_cut_at_page_chars() -> None:
    web = Web({"https://example.org/long": _html(b"<p>" + b"word " * 5000 + b"</p>")})
    pages = PageReader.from_settings(AssistantWebSettings(page_chars=500), getter=web)
    assert len(pages.read("https://example.org/long").text) == 500


# --------------------------------------------------------------------- search


def test_searxng_results_are_parsed_as_data() -> None:
    body = json.dumps(
        {
            "query": "anything",
            "results": [
                {"url": "https://a.example.org/x", "title": "<b>A</b>", "content": "one"},
                {"url": "https://a.example.org/x", "title": "duplicate"},
                {"url": "javascript:alert(1)", "title": "not a page"},
                {"url": "https://b.example.org/" + "y" * 3000},
                "not an object",
                {"url": "https://c.example.org/z", "title": "C"},
            ],
        }
    )
    hits = parse_searxng(body)
    assert [h.url for h in hits] == ["https://a.example.org/x", "https://c.example.org/z"]
    assert hits[0].title == "A" and hits[0].snippet == "one"
    assert [h.url for h in parse_searxng(body, 1)] == ["https://a.example.org/x"]
    with pytest.raises(SearchUnavailable):
        parse_searxng(b"<html>too many requests</html>")


def test_searxng_is_sent_the_query_and_nothing_else() -> None:
    seen: list[tuple[str, dict]] = []

    def getter(url: str, headers: dict, timeout: float):
        seen.append((url, headers))
        return 200, {}, json.dumps({"results": [{"url": "https://e.example.org/"}]}).encode()

    search = SearxngSearch("http://searxng:8080/search", getter=getter)
    assert search.name == "searxng"
    assert [h.url for h in search.search("what changed in 4.2", 3)] == ["https://e.example.org/"]
    url, headers = seen[0]
    assert url.startswith("http://searxng:8080/search?q=what+changed+in+4.2&format=json")
    assert not any("key" in name.lower() or "token" in name.lower() for name in headers)
    assert "Authorization" not in headers and "Cookie" not in headers

    def refusing(status: int):
        return lambda url, headers, timeout: (status, {}, b"")

    with pytest.raises(SearchUnavailable, match="429"):
        SearxngSearch("http://s/search", getter=refusing(429)).search("q")
    with pytest.raises(SearchUnavailable, match="format=json"):
        SearxngSearch("http://s/search", getter=refusing(403)).search("q")


def test_no_search_service_means_no_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PHEASANT_WEB_SEARCH_URL", raising=False)
    assert AssistantWebSettings().provider == "searxng"
    assert provider_for(AssistantWebSettings()) is None
    monkeypatch.setenv("PHEASANT_WEB_SEARCH_URL", "http://searxng:8080")
    assert isinstance(provider_for(AssistantWebSettings()), SearxngSearch)
    assert search_endpoint(AssistantWebSettings()) == "http://searxng:8080/search"
    configured = AssistantWebSettings(search_url="https://search.example.org/searx/search/")
    assert search_endpoint(configured) == "https://search.example.org/searx/search"
    assert search_endpoint(AssistantWebSettings(search_url="file:///etc/passwd")) is None
    assert search_endpoint(AssistantWebSettings(search_url="searxng:8080")) is None


def test_brave_is_refused_with_the_way_forward() -> None:
    with pytest.raises(ValueError, match="searxng"):
        AssistantWebSettings(provider="brave")
    with pytest.raises(ValueError, match="must be one of"):
        AssistantWebSettings(provider="bing")


def test_the_endpoint_getter_follows_no_redirect() -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from pheasant.web.search import endpoint_getter

    sent = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            sent.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
            if self.path.startswith("/search"):
                self.send_response(302)
                self.send_header("Location", "http://example.invalid/elsewhere")
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"results": []}')

        def log_message(self, *args) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        assert endpoint_getter(f"{base}/search?q=x", {}, 5.0)[0] == 302
        assert endpoint_getter(f"{base}/ok", {}, 5.0)[0] == 200
        assert sent == [("/search", b"q=x"), ("/ok", b"")]
    finally:
        server.shutdown()
        server.server_close()


def test_the_standalone_default_is_off() -> None:
    assert AssistantWebSettings().mode == "off"
    with pytest.raises(ValueError):
        AssistantWebSettings(mode="sometimes")


# ------------------------------------------------------------------- the words


def test_web_and_noweb_choose_for_one_answer() -> None:
    read = keywords.read("@web what changed in the latest release")
    assert read.web == "always" and read.web_switch is None
    assert read.text.strip() == "what changed in the latest release"
    assert keywords.read("@noweb our refund policy").web == "off"
    assert keywords.read("@online @table compare the plans").web == "always"
    assert keywords.read("what about @web in the middle").web is None


@pytest.mark.parametrize("word", ["on", "off", "status", "Status."])
def test_web_alone_with_a_switch_word_sets_the_region(word: str) -> None:
    read = keywords.read(f"@web {word}")
    assert read.web_switch == word.lower().rstrip(".") and read.web is None
    assert keywords.read("@web on the history of rivers").web_switch is None


def test_the_switch_says_what_is_now_in_force() -> None:
    text = render(
        {
            "settings": {"mode": "fallback", "keep": True},
            "connected": False,
            "source": "web-research",
        },
        "on",
    )
    assert text.startswith("Web research is now on: the web is read when the knowledge base cannot")
    assert "PHEASANT_WEB_SEARCH_URL" in text and "web-research source" in text
    assert render({"settings": {"mode": "off"}}, "status").startswith("Web research is off")


# ------------------------------------------------------------- the operation


@pytest.mark.parametrize(
    ("value", "mode"),
    [
        (None, None),
        ("auto", None),
        ("", None),
        ("on", "fallback"),
        (True, "fallback"),
        (False, "off"),
        ("always", "always"),
        ("off", "off"),
    ],
)
def test_a_request_names_a_mode_or_leaves_it_to_the_region(value, mode) -> None:
    assert web_research.request_mode(value) == mode


def test_a_malformed_request_mode_is_refused() -> None:
    with pytest.raises(InvalidRequest, match="web must be one of"):
        web_research.request_mode("sometimes")


def _payload(**extra) -> dict:
    return {"citations": [], "route": {"intent": "lookup"}, **extra}


def test_when_web_research_runs() -> None:
    cited = [{"index": 1, "used": True}]
    assert web_research.should_run("off", _payload())[0] is False
    assert web_research.should_run("fallback", _payload())[0] is True, "nothing was cited"
    assert web_research.should_run("fallback", _payload(citations=cited))[0] is False
    rejected = {**_payload(citations=cited), "decisions": {"accepted": False}}
    assert web_research.should_run("fallback", rejected)[0] is True
    assert (
        web_research.should_run(
            "fallback", _payload(citations=cited, termination_reason="insufficient_evidence")
        )[0]
        is True
    )
    assert web_research.should_run("always", _payload(citations=cited))[0] is True
    for skipped in (
        _payload(inventory={"tool": "describe_knowledge_base"}),
        _payload(keywords={"search": True}),
        _payload(route={"intent": "compose"}),
        _payload(workflow="unwatch"),
    ):
        assert web_research.should_run("always", skipped)[0] is False


def test_searxng_diversifies_without_losing_site_results() -> None:
    urls = [
        "https://a.test/a?utm_source=news",
        "https://a.test/a#ref",
        "https://[bad",
        "https://user:pass@a.test/x",
        "https://a.test/b",
        "https://a.test/c",
        "https://other.test/item",
        "https://a.test/b?id=2",
    ]
    body = json.dumps({"results": [{"url": url} for url in urls]})
    assert [h.url for h in parse_searxng(body)] == [urls[i] for i in [0, 4, 6, 5, 7]]
    assert parse_searxng(body, 0) == []
    assert parse_searxng('{"results": []}') == []
    for bad in [
        "{}",
        '{"results": {}}',
        '{"results": [], "unresponsive_engines": [["x","timeout"]]}',
    ]:
        with pytest.raises(SearchUnavailable):
            parse_searxng(bad)
