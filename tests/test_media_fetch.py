from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pheasant.media.trouble import Unreadable
from pheasant.web.media_fetch import Fetcher

BODY = b"\x00\x00\x00\x18ftypmp42" + b"v" * 5000


@pytest.fixture
def site():
    asked: list[str] = []

    class Page(BaseHTTPRequestHandler):
        def do_HEAD(self):  # noqa: N802
            self._answer(False)

        def do_GET(self):  # noqa: N802
            self._answer(True)

        def _answer(self, body: bool) -> None:
            asked.append(f"{self.command} {self.path}")
            where = {"/moved.mp4": "/tour.mp4", "/inward.mp4": "http://169.254.169.254/x.mp4"}
            where["/sneaky.mp4"] = "/private/x.mp4"
            if self.path in where:
                self.send_response(302)
                self.send_header("Location", where[self.path])
                self.end_headers()
                return
            told, kind = BODY, "video/mp4"
            if self.path == "/robots.txt":
                told, kind = b"User-agent: *\nDisallow: /private/\n", "text/plain"
            if self.path == "/page.mp4":
                told, kind = b"<html></html>", "text/html"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(told)))
            self.end_headers()
            if body:
                self.wfile.write(told)

        def log_message(self, *_args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", asked
    server.shutdown()


def test_a_file_is_kept_through_a_redirect(site, tmp_path):
    base, _ = site
    got = Fetcher(allow_private=True).keep(f"{base}/moved.mp4", tmp_path, "a.mp4", 1 << 20)
    assert got.read_bytes() == BODY
    assert [one.name for one in tmp_path.iterdir()] == ["a.mp4"]


def test_robots_is_asked_again_after_a_redirect(site, tmp_path):
    base, asked = site
    for path in ("/private/x.mp4", "/sneaky.mp4"):
        with pytest.raises(Unreadable, match=r"robots\.txt"):
            Fetcher(allow_private=True).keep(base + path, tmp_path, "a.mp4", 1 << 20)
    assert not [one for one in asked if "private" in one]


def test_a_private_address_is_refused_before_it_is_asked(site, tmp_path):
    base, asked = site
    with pytest.raises(Unreadable, match="not a public address"):
        Fetcher().keep(f"{base}/tour.mp4", tmp_path, "a.mp4", 1 << 20)
    assert asked == []


def test_a_page_or_a_file_over_the_limit_leaves_nothing_behind(site, tmp_path):
    base, _ = site
    fetcher = Fetcher(allow_private=True)
    with pytest.raises(Unreadable, match="web page"):
        fetcher.keep(f"{base}/page.mp4", tmp_path, "a.mp4", 1 << 20)
    with pytest.raises(Unreadable, match="larger than"):
        fetcher.keep(f"{base}/tour.mp4", tmp_path, "a.mp4", 1000)
    assert list(tmp_path.iterdir()) == []


def test_a_look_reads_no_body(site):
    base, asked = site
    seen = Fetcher(allow_private=True).look(f"{base}/tour.mp4")
    assert (seen["size_bytes"], seen["mime_type"]) == (len(BODY), "video/mp4")
    assert not [one for one in asked if one == "GET /tour.mp4"]


def test_a_cloud_metadata_address_is_refused_even_where_private_ones_are_allowed():
    with pytest.raises(Unreadable, match="not an address"):
        Fetcher(allow_private=True).look("http://169.254.169.254/latest/a.mp4")


def test_a_site_that_does_not_answer_is_not_blamed_on_its_rules():
    from pheasant.media.trouble import Later

    with pytest.raises(Later, match="did not answer"):
        Fetcher(allow_private=True).look("http://127.0.0.1:9/a.mp4")
