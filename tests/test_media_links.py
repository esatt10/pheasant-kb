from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.server import create_mcp_tools
from pheasant.media.trouble import Trouble
from pheasant.persistence import media_link_tables as links
from pheasant.persistence import media_tables as tables
from pheasant.services import media_links, media_view, media_work, quick_add, source_browser
from pheasant.services.errors import InvalidRequest

FILM = b"\x00\x00\x00\x18ftypmp42" + b"v" * 4000
TUBE = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
WORDS = "WEBVTT\n\n00:00:01.000 --> 00:00:04.000\nCheck the self-closing hinge first.\n"
PAGE = """<!doctype html><html><head><title>Fire door check</title></head><body><main>
<h1>Fire door check</h1><p>The quokka hinge is checked every week by the warden on duty.</p>
<video controls title="The weekly check"><source src="/check.mp4">
<track kind="captions" src="/check.vtt" srclang="en"></video>
<iframe src="https://www.youtube.com/embed/dQw4w9WgXcQ" title="How it closes"></iframe>
</main><aside><video controls src="/advert.mp4"></video></aside></body></html>"""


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
            held = {
                "/guide.html": (PAGE.encode(), "text/html"),
                "/second.html": (PAGE.replace("weekly", "yearly").encode(), "text/html"),
                "/check.mp4": (FILM, "video/mp4"),
                "/check.vtt": (WORDS.encode(), "text/vtt"),
            }.get(self.path)
            self.send_response(200 if held else 404)
            self.send_header("Content-Type", held[1] if held else "text/plain")
            self.send_header("Content-Length", str(len(held[0]) if held else 0))
            self.end_headers()
            if body and held:
                self.wfile.write(held[0])

        def log_message(self, *_args: Any) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", asked
    server.shutdown()


@pytest.fixture
def region(tmp_path, site, monkeypatch):
    base, _ = site
    monkeypatch.setattr(
        media_links,
        "_details",
        lambda _fetcher, _link: {
            "title": "How it closes",
            "channel": "Doors",
            "duration_ms": 95000,
        },
    )
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "links",
                "defaults": "standalone",
                "state_path": str(tmp_path / "state"),
                "exports_path": str(tmp_path / "exports"),
                "workspace_root": str(tmp_path),
            },
            "security": {"allow_agent_private_urls": True},
            "ingestion": {
                "extractor": {"html_text": True},
                "media": {"pages": "auto", "recordings": "words", "pictures": {"provider": "stub"}},
            },
            "sources": [
                {
                    "name": "site",
                    "type": "web_collection",
                    "path": "/unused",
                    "urls": [f"{base}/guide.html"],
                    "connector": {"allow_experimental": True},
                }
            ],
        }
    )
    return create_mcp_tools(config)


def _sync(tools: Any, source: str, mode: str = "incremental") -> Any:
    return tools.engine.sync_source(source, mode)


def _card(tools: Any) -> media_view.PlaceRequest:
    rows = tools.state.rows("SELECT id FROM artifacts WHERE path=?", (TUBE,))
    return media_view.PlaceRequest(document=str(rows[0]["id"]))


def test_a_check_says_what_happens_and_adds_nothing(region, site):
    base, asked = site
    told = media_links.check(
        region.services,
        [f"{base}/check.mp4", TUBE, "https://example.com/about"],
        allow_private=True,
    )
    film, tube, page = told["links"]
    assert (film["outcome"], film["size_bytes"]) == ("full_record", len(FILM))
    assert film["estimate"]["dollars"] >= 0 and not film["estimate"]["exact"]
    assert (tube["outcome"], tube["title"]) == ("link_card", "How it closes")
    assert tube["embed"].startswith("https://www.youtube-nocookie.com/embed/")
    assert (page["outcome"], page["readable"]) == ("cannot", False)
    assert "GET /check.mp4" not in asked
    assert region.state.rows("SELECT 1 FROM media_links") == []


def test_an_agent_is_kept_from_private_addresses(region, site):
    base, asked = site
    told = media_links.check(region.services, [f"{base}/check.mp4"], allow_private=False)
    assert told["links"][0]["outcome"] == "cannot"
    assert asked == []


def test_a_link_card_is_found_by_its_notes_and_never_downloaded(region, site):
    base, asked = site
    done = quick_add.add_targets(region.services, quick_add.AddTargetRequest(TUBE))
    assert [one["name"] for one in done["sources"]] == ["videos"]
    _sync(region, "videos")
    told = media_links.note(region.services, _card(region), 62_000, "The latch clicks twice", "ann")
    assert told["link"]["notes"][0]["noted_by"] == "ann"
    _sync(region, "videos")
    told = media_view.record(region.services, _card(region))
    moment = told["units"][-1]
    assert (moment["start_ms"], moment["link"]) == (62_000, f"{TUBE}&t=62s")
    found = region.search_context("links", "latch clicks twice")["results"]
    assert any((hit.get("place") or {}).get("start_ms") == 62_000 for hit in found)
    assert tables.job(region.state, told["document"]["id"]) is None
    assert asked == []
    media_links.drop_note(region.services, _card(region), told["link"]["notes"][0]["id"])
    _sync(region, "videos")
    assert len(media_view.record(region.services, _card(region))["units"]) == 1


def test_a_note_outside_the_video_is_refused(region):
    media_links.add(region.services, [TUBE])
    _sync(region, "videos")
    with pytest.raises(InvalidRequest, match="outside the video"):
        media_links.note(region.services, _card(region), 96_000, "late")


def test_videos_in_a_page_are_listed_and_wait_for_a_yes(region, site):
    base, asked = site
    _sync(region, "site")
    told = media_links.found(region.services)
    assert {one["url"]: one["outcome"] for one in told["videos"]} == {
        f"{base}/check.mp4": "full_record",
        TUBE: "link_card",
    }
    assert not [one for one in asked if "check." in one or "advert" in one]
    media_links.size_found(region.state)
    offers = {one["url"]: one["estimate"] for one in media_links.found(region.services)["videos"]}
    assert offers[f"{base}/check.mp4"] is not None and not offers[f"{base}/check.mp4"]["exact"]
    assert [one for one in asked if "check.mp4" in one] == ["HEAD /check.mp4"]
    media_links.take_found(region.services, [TUBE], dismiss=True)
    assert [one["url"] for one in media_links.found(region.services)["videos"]] == [
        f"{base}/check.mp4"
    ]
    _sync(region, "site", "full")
    assert len(media_links.found(region.services)["videos"]) == 1


def test_a_found_video_and_its_page_name_each_other(region, site):
    base, asked = site
    media_links_source = region.config.sources[0]
    media_links_source.urls = [f"{base}/guide.html", f"{base}/second.html"]
    _sync(region, "site")
    done = media_links.take_found(region.services, [f"{base}/check.mp4"], allow_private=True)
    assert done["sources"] == ["videos"]
    result = _sync(region, "videos")
    assert result.status == "healthy"
    rows = region.state.rows("SELECT id, relative_path FROM artifacts WHERE source_id='videos'")
    assert [row["relative_path"].rsplit("/", 1)[1] for row in rows] == ["The weekly check.mp4"]
    held = media_view.record(region.services, media_view.PlaceRequest(document=rows[0]["id"]))
    assert len(held["pages"]) == 2
    page = media_view.record(
        region.services, media_view.PlaceRequest(document=held["pages"][0]["document"])
    )
    assert {one["url"]: one["document"] for one in page["videos"]}[f"{base}/check.mp4"] == str(
        rows[0]["id"]
    )
    row = links.link(region.state, "videos", f"{base}/check.mp4")
    assert "self-closing hinge" in row["captions"]
    assert asked.count("GET /check.mp4") == 1
    assert [r["state"] for r in tables.counts(region.state, "links")] == ["measuring"]
    _sync(region, "videos")
    assert asked.count("GET /check.mp4") == 1


def test_a_removed_link_leaves_nothing(region):
    media_links.add(region.services, [TUBE])
    _sync(region, "videos")
    media_links.remove(region.services, [TUBE])
    _sync(region, "videos")
    assert region.state.rows("SELECT 1 FROM artifacts WHERE source_id='videos'") == []
    assert region.state.rows("SELECT 1 FROM media_links") == []


def test_details_that_cannot_be_refreshed_are_deleted(region, monkeypatch):
    media_links.add(region.services, [TUBE])
    links.change(region.state, "videos", TUBE, next_check_at="2020-01-01T00:00:00+00:00")

    def gone(*_: Any) -> Any:
        raise Trouble("the video is not there any more", "gone")

    monkeypatch.setattr(media_links, "_details", gone)
    asked: list[str] = []
    media_links.refresh_due(region.config, region.state, lambda name, mode: asked.append(name))
    row = links.link(region.state, "videos", TUBE)
    assert (row["title"], row["channel"], row["duration_ms"]) == ("", "", None)
    assert row["url"] == TUBE and "not there" in row["problem"]
    assert asked == ["videos"]


def test_google_reads_nothing_until_an_admin_allows_it(region):
    media_links.add(region.services, [TUBE])
    _sync(region, "videos")
    with pytest.raises(InvalidRequest, match="has not let Google"):
        media_links.ask_google(region.services, _card(region))


def test_a_video_search_without_a_service_says_so(region):
    told = media_links.search(region.services, "fire doors")
    assert told["videos"] == [] and "Connect" in told["says"]


def test_a_card_reads_one_time_like_any_recording(region):
    media_links.add(region.services, [TUBE])
    _sync(region, "videos")
    media_links.note(region.services, _card(region), 30_000, "The strip is worn")
    _sync(region, "videos")
    read = source_browser.read_document(
        region.services, source_browser.ReadRequest(path=_card(region).document, start=29, end=31)
    )
    assert "The strip is worn" in read["content"]
    assert read["media"]["parts"][0]["start_ms"] == 30_000


def test_status_counts_what_waits(region, site):
    base, _ = site
    media_links.add(region.services, [f"{base}/check.mp4"], allow_private=True)
    _sync(region, "videos")
    told = media_work.status(region.services)
    assert told["on"] and told["files_not_read"][0]["state"] == "measuring"
    assert region.describe_source("links", "videos")["media"]["files"] == 1


def test_a_private_file_a_person_added_is_fetched_and_one_bad_link_stops_nothing(region, site):
    base, asked = site
    region.engine.config.security.allow_agent_private_urls = False
    source = media_links.add(region.services, [f"{base}/check.mp4", TUBE], allow_private=True)[
        "sources"
    ][0]
    links.add(
        region.state,
        source,
        {"url": f"{base}/gone.mp4", "kind": "file", "site": "gone"},
        None,
    )
    _sync(region, source)
    assert "GET /check.mp4" in asked
    assert "GET /gone.mp4" not in asked
    problems = {row["url"]: row["problem"] for row in links.links(region.state, source)}
    assert problems[f"{base}/check.mp4"] is None
    assert problems[f"{base}/gone.mp4"] == "it is not a public address"
    assert region.state.rows("SELECT 1 FROM artifacts WHERE path=?", (TUBE,))
