from __future__ import annotations

import pytest

from pheasant.web import page_videos, video_sites

BASE = "https://shop.example.com/guides/fire-doors"


def _urls(html: str) -> list[str]:
    return [one.url for one in page_videos.find(html, BASE).videos]


@pytest.mark.parametrize(
    ("said", "kind", "kept"),
    [
        (
            "https://youtu.be/dQw4w9WgXcQ?t=42",
            "youtube",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        ),
        (
            "https://www.youtube.com/shorts/dQw4w9WgXcQ",
            "youtube",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        ),
        (
            "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ",
            "youtube",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        ),
        (
            "https://player.vimeo.com/video/76979871?h=8272103f6e",
            "vimeo",
            "https://vimeo.com/76979871/8272103f6e",
        ),
        (
            "https://cdn.example.com/a/tour.mp4?x=1#t=3",
            "file",
            "https://cdn.example.com/a/tour.mp4?x=1",
        ),
        ("https://pod.example.com/ep/41.mp3", "file", "https://pod.example.com/ep/41.mp3"),
        (
            "https://www.tiktok.com/@pheasant/video/7301",
            "site",
            "https://www.tiktok.com/@pheasant/video/7301",
        ),
        (
            "https://contoso.sharepoint.com/:v:/s/ops/Ea1",
            "drive",
            "https://contoso.sharepoint.com/:v:/s/ops/Ea1",
        ),
    ],
)
def test_a_link_says_what_it_is(said, kind, kept):
    link = video_sites.identify(said)
    assert link is not None
    assert (link.kind, link.url) == (kind, kept)


@pytest.mark.parametrize(
    "said",
    [
        "https://www.youtube.com/@pheasant",
        "https://www.youtube.com/playlist?list=PL1",
        "https://vimeo.com/blog",
        "https://example.com/readme.ts",
        "https://www.instagram.com/pheasant",
        "javascript:alert(1)",
        "not a link",
    ],
)
def test_a_page_that_is_no_video_is_left_to_the_other_sources(said):
    assert video_sites.identify(said) is None


def test_a_time_opens_the_sites_own_player_there():
    link = video_sites.identify("https://youtu.be/dQw4w9WgXcQ")
    assert link.at(83_000) == "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=83s"
    assert link.embed == "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ"


def test_videos_in_the_article_are_found_with_their_captions():
    html = """<title>Fire doors</title><article><h2>Weekly check</h2>
    <video controls title="The check"><source src="/v/check.webm"><source src="/v/check.mp4">
    <track kind="captions" src="/v/check.vtt" srclang="en"></video>
    <figure><iframe src="https://www.youtube.com/embed/dQw4w9WgXcQ" title="YouTube video player">
    </iframe><figcaption>How it closes</figcaption></figure>
    <script type="application/ld+json">{"@graph":[{"@type":"VideoObject","name":"Closing",
    "duration":"PT2M5S","embedUrl":"https://www.youtube.com/embed/dQw4w9WgXcQ"}]}</script>
    </article>"""
    page = page_videos.find(html, BASE)
    first, second = page.videos
    assert first.url == "https://shop.example.com/v/check.mp4"
    assert first.captions == "https://shop.example.com/v/check.vtt"
    assert first.title == "The check"
    assert (second.title, second.duration_ms) == ("Closing", 125_000)
    assert page.title == "Fire doors"


@pytest.mark.parametrize(
    "html",
    [
        "<div class='ad-slot ads'><video controls src='/promo.mp4'></video></div>",
        "<aside><iframe src='https://www.youtube.com/embed/dQw4w9WgXcQ'></iframe></aside>",
        "<footer><video controls src='/brand.mp4'></video></footer>",
        "<iframe src='https://imasdk.googleapis.com/js/core/bridge.html'></iframe>",
        "<iframe src='https://securepubads.g.doubleclick.net/x/video/player'></iframe>",
        "<video autoplay muted loop src='/hero.mp4'></video>",
        "<div style='display:none'><video controls src='/hidden.mp4'></video></div>",
        "<iframe width='1' height='1' src='https://www.youtube.com/embed/dQw4w9WgXcQ'></iframe>",
        "<video controls src='https://ads.example.net/spot.mp4'></video>",
    ],
)
def test_ads_hidden_players_and_silent_loops_are_never_offered(html):
    page = page_videos.find(f"<main>{html}</main>", BASE)
    assert page.videos == ()
    assert page.unreached == ()


def test_a_player_that_cannot_be_reached_is_said():
    html = "<main><video controls src='blob:https://shop.example.com/9f'></video></main>"
    page = page_videos.find(html, BASE)
    assert page.videos == () and page.unreached == (BASE,)
    pieces = "<video controls><source src='https://cdn.example.com/a/master.m3u8'></video>"
    assert page_videos.find(pieces, BASE).unreached == ("https://cdn.example.com/a/master.m3u8",)


def test_the_same_video_twice_on_a_page_is_one_video():
    once = "<iframe src='https://www.youtube.com/embed/dQw4w9WgXcQ?rel=0'></iframe>"
    assert _urls(once + once) == ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"]


def test_broken_markup_does_not_stop_a_page():
    assert _urls("<video controls src='/a.mp4'><div></video></span><![x <a") == [
        "https://shop.example.com/a.mp4"
    ]
