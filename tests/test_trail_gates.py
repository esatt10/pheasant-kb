from __future__ import annotations

from datetime import UTC, datetime

import pytest

pytest.importorskip("pheasant_capture")

from pheasant_capture import gates, sessions, trail  # noqa: E402

from pheasant.config.schema import EmbeddingsSettings  # noqa: E402
from pheasant.search.vector_store import build_embedder  # noqa: E402

ON = {**trail.DEFAULT_SETTINGS, "collectors": {"extension": True, "folder": True, "agent": True}}
NOON = datetime(2026, 12, 21, 12, 0, tzinfo=UTC).timestamp()

REPLAY = [
    ("Rotating gateway credentials nightly", 2, True),
    ("Gateway credential rotation runbook", 1, True),
    ("How the zeppelin launch window is chosen", 0, True),
    ("Zeppelin hangar safety checklist", 1, True),
    ("Kubernetes ingress gateway timeouts", 2, True),
    ("Quarterly roadmap for the gateway team", 1, True),
    ("Best banana bread recipe", 0, False),
    ("Celebrity gossip roundup", 0, False),
    ("Weather in Lisbon this weekend", 0, False),
    ("Football transfer rumours", 0, False),
    ("Cheap flights to Bali", 0, False),
    ("Funny cat videos compilation", 0, False),
    ("Knitting a winter scarf", 0, False),
    ("Garden tomato watering tips", 0, False),
]


def _anchors(embed) -> gates.Anchors:
    anchors = gates.Anchors(
        gaps=["how is the zeppelin launch window chosen"],
        watched=["which gateway credentials rotate nightly"],
        recent=["zeppelin hangar safety"],
        entities=["Zeppelin", "Kubernetes"],
    )
    texts = [*anchors.gaps, *anchors.watched, *anchors.recent]
    anchors.vectors = dict(zip(texts, embed(texts), strict=False))
    return anchors


def test_a_labelled_browsing_replay_is_kept_and_dropped_as_labelled() -> None:
    embed = build_embedder(EmbeddingsSettings(provider="stub")).embed
    anchors = _anchors(embed)
    right = 0
    for title, hits, keep in REPLAY:
        score = gates.gate2(title, anchors, embed=embed, kb_hits=hits, company_id=None).score()
        right += (score >= ON["threshold"]) == keep
    assert right / len(REPLAY) >= 0.85, right


def test_relevance_names_each_signal() -> None:
    embed = build_embedder(EmbeddingsSettings(provider="stub")).embed
    signals = gates.gate2(
        "Zeppelin launch window on Kubernetes",
        _anchors(embed),
        embed=embed,
        kb_hits=1,
        company_id="acme",
    )
    assert {"kb_documents", "entities", "company", "gaps"} <= set(signals.values)
    assert signals.detail["company_id"] == "acme"
    assert 0 < signals.score() <= 1


def test_gate0_drops_before_anything_is_read() -> None:
    off = trail.DEFAULT_SETTINGS
    assert gates.gate0("extension", "https://example.org/a", NOON, off) == "collector_off"
    assert gates.gate0("extension", "https://example.org/a", NOON, ON) is None
    assert gates.gate0("extension", "https://www.chase.com/login", NOON, ON) == "preset:banking"
    assert gates.gate0("extension", "https://mail.example.com/x", NOON, ON) == "preset:mail"
    rules = {**ON, "never_collect": ["news.example", "example.org/private"]}
    assert gates.gate0("extension", "https://a.news.example/p", NOON, rules).startswith("never")
    assert gates.gate0("extension", "https://example.org/private/x", NOON, rules)
    assert gates.gate0("extension", "https://example.org/public", NOON, rules) is None
    assert gates.gate0("extension", "https://example.org", NOON, {**ON, "paused": True})
    assert gates.gate0("extension", "https://example.org", NOON, {**ON, "paused_until": NOON + 9})
    office = {**ON, "schedule": {"days": [0, 1, 2, 3, 4], "start": "09:00", "end": "17:00"}}
    assert gates.gate0("extension", "https://example.org", NOON, office) is None
    sunday = datetime(2026, 12, 20, 12, 0, tzinfo=UTC).timestamp()
    assert gates.gate0("extension", "https://example.org", sunday, office) == "outside_schedule"


def test_gate1_honours_the_device() -> None:
    declined = {"signals": {"device": {"keep": False, "reason": "short_dwell"}}}
    assert gates.gate1(declined) == "device:short_dwell"
    assert gates.gate1({"signals": {"device": {"keep": True}}}) is None


def test_sessions_split_on_a_topic_shift() -> None:
    gateway = gates.terms("gateway credentials rotation nightly secrets vault runbook ops")
    cooking = gates.terms("banana bread recipe flour butter oven sugar baking")
    assert sessions.shifted(gateway, cooking)
    assert not sessions.shifted(gateway, gates.terms("gateway runbook credentials vault ops x"))
    assert sessions.folder_of("s-1", NOON) == "trail/2026-12-21/s-1"
