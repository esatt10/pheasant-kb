from __future__ import annotations

import json
import random

from pheasant.media import captions, kinds, moments, sponsors
from pheasant.media.captions import Said


def test_a_transport_stream_is_told_from_typescript_by_its_first_bytes():
    stream = (b"\x47" + b"\x00" * 187) * 4
    assert kinds.kind_of("clip.ts", stream) == kinds.VIDEO
    assert kinds.kind_of("app.ts", b"export const G = 1;\n" * 40) is None
    assert kinds.kind_of("app.ts") is None
    assert kinds.kind_of("drawing.svg") is None


def test_every_listed_format_has_a_kind_and_a_type():
    for suffix in kinds.PICTURES:
        assert kinds.kind_of(f"a{suffix.upper()}") == kinds.PICTURE
    for suffix in kinds.VIDEOS - {".ts", ".mts"}:
        assert kinds.kind_of(f"a{suffix}") == kinds.VIDEO and kinds.mime_of(f"a{suffix}")
    for suffix in kinds.AUDIOS:
        assert kinds.kind_of(f"a{suffix}") == kinds.AUDIO and kinds.mime_of(f"a{suffix}")


def test_moments_cover_everything_with_no_gap_and_none_over_two_minutes():
    dice = random.Random(7)
    for _ in range(300):
        length = dice.randint(1, 5_000_000)
        made = moments.cut(
            length,
            [dice.randint(0, length) for _ in range(dice.randint(0, 60))],
            [dice.randint(0, length) for _ in range(dice.randint(0, 200))],
            [dice.randint(0, length) for _ in range(dice.randint(0, 4))],
            quiet=dice.random() < 0.3,
        )
        assert made[0].start_ms == 0 and made[-1].end_ms == length
        assert all(a.end_ms == b.start_ms for a, b in zip(made, made[1:], strict=False))
        assert all(0 < m.end_ms - m.start_ms <= moments.LONGEST_MS for m in made)


def test_a_moment_ends_where_a_picture_change_and_a_pause_meet():
    made = moments.cut(100_000, [20_000, 45_000], [21_000, 70_000])
    assert made[0].end_ms == 21_000
    assert made[1].end_ms == 100_000 or made[1].end_ms > 70_000


def test_a_still_picture_is_cut_at_the_first_pause_after_a_minute():
    assert moments.cut(200_000, [], [30_000, 64_000, 130_000])[0].end_ms == 64_000


def test_a_sponsor_edge_forces_a_cut():
    ends = {m.end_ms for m in moments.cut(300_000, [], [64_000], [100_000, 150_000])}
    assert {100_000, 150_000} <= ends


def test_a_long_recording_is_cut_at_a_pause_under_the_limit():
    limit = 7_000_000
    made = moments.pieces(16_000_000, [(6_800_000, 6_801_000), (13_000_000, 13_002_000)], limit)
    assert [m.end_ms for m in made] == [6_800_500, 13_001_000, 16_000_000]
    assert all(m.end_ms - m.start_ms <= limit for m in moments.pieces(30_000_000, [], limit))


def test_web_captions_keep_words_times_and_voices():
    rows = captions.cues(
        "WEBVTT\n\n1\n00:01.000 --> 00:03.500\n<v Ana>Open the <b>valve</b> &amp; wait\n\n"
        "00:00:04.000 --> 00:00:05.000 align:start\nBen: Now close it\n"
    )
    assert [(r.start_ms, r.end_ms, r.speaker, r.text) for r in rows] == [
        (1000, 3500, "Ana", "Open the valve & wait"),
        (4000, 5000, "Ben", "Now close it"),
    ]
    assert captions.cues(captions.to_vtt(rows)) == rows


def test_srt_and_rolling_captions():
    srt = (
        "1\r\n00:00:01,000 --> 00:00:02,000\r\nhello\r\n\r\n"
        "2\r\n00:00:02,000 --> 00:00:03,000\r\nhello there\r\n"
    )
    assert [r.text for r in captions.cues(srt)] == ["hello", "there"]


def test_a_plain_transcript_keeps_its_words_and_its_own_times():
    rows = captions.parse("a.transcript.txt", "[0:05] Ana: Hi.\nMore.\n[1:10] Bye.", 90_000)
    assert [(r.start_ms, r.end_ms, r.speaker, r.text) for r in rows] == [
        (5000, 70_000, "Ana", "Hi. More."),
        (70_000, 90_000, None, "Bye."),
    ]
    loose = captions.parse("a.transcript.txt", "One. Two two.", 10_000)
    assert " ".join(r.text for r in loose) == "One. Two two." and loose[-1].end_ms == 10_000


def _talk():
    return [Said(n * 5000, n * 5000 + 5000, f"line {n}") for n in range(40)]


def test_sponsor_segments_are_joined_and_rated():
    def ask(_system, text):
        assert "[SCREEN] USE CODE BIRD" in text
        return (
            "```json\n"
            + json.dumps(
                {
                    "segments": [
                        {"first": 10, "last": 13, "sponsor": "Acme", "certainty": 0.95},
                        {"first": 14, "last": 15, "sponsor": "acme", "certainty": 0.8},
                        {"first": 30, "last": 32, "sponsor": "Maybe", "certainty": 0.5},
                        {"first": 90, "last": 99, "sponsor": "Outside", "certainty": 0.9},
                    ]
                }
            )
            + "\n```"
        )

    found = sponsors.find(_talk(), [(52_000, "USE CODE BIRD")], ask)
    assert [(s.start_ms, s.end_ms, s.mark) for s in found] == [
        (50_000, 80_000, "sure"),
        (150_000, 165_000, "unsure"),
    ]
    assert sponsors.mark_for(found, 50_000, 80_000).sponsor == "Acme"
    assert sponsors.mark_for(found, 80_000, 150_000) is None


def test_asking_about_sponsors():
    assert sponsors.asks_about_sponsors("Who sponsored this?")
    assert sponsors.asks_about_sponsors("what was the promo code")
    assert not sponsors.asks_about_sponsors("How do I open the valve?")


def test_a_short_moment_with_two_slides_shows_both():
    from pheasant.media.moments import Moment, still_times

    assert still_times(Moment(0, 11_000), [5_500]) == [1_000, 6_200]
    assert still_times(Moment(0, 11_000), []) == [1_000]


def test_a_passage_over_two_pages_opens_at_the_page_that_answers(monkeypatch):
    from pheasant.search import media_hits

    lines = {
        1: [{"text": "Output by turbine", "box": [0, 0, 9, 9]}],
        2: [{"text": "Seal ring worn by eleven percent", "box": [1, 1, 9, 9]}],
    }
    monkeypatch.setattr(media_hits.tables, "part", lambda _s, _c, _k, page: {"lines": lines[page]})
    place = {
        "kind": "page",
        "page": 1,
        "pages": [1, 2],
        "still": "page-00001",
        "content_id": "c",
        "artifact_id": "a",
    }

    def shown(query, pictures=()):
        hits = [{"chunk_id": "x", "place": dict(place)}]
        media_hits.finish(object(), query, hits, pictures)
        return hits[0]["place"]

    worn = shown("how worn is the seal ring")
    assert (worn["page"], worn["still"]) == (2, "page-00002")
    assert worn["boxes"][0]["text"].startswith("Seal ring")
    assert shown("output of each turbine")["page"] == 1
    looked = {
        "chunk_id": "x",
        "place": {**place, "page": 2, "still": "page-00002", "matched": True},
    }
    assert shown("output of each turbine", [looked])["page"] == 2
