# ruff: noqa: F811
from __future__ import annotations

import asyncio
import json
import random
import time
from typing import Any

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("pheasant_capture")

from pheasant_capture.highlights import anchor  # noqa: E402

from tests.test_private_visibility import KB, region  # noqa: E402, F401

WORDS = (
    "the heron waits in shallow water while the tide turns over the estuary and small fish"
    " gather near the reeds where light falls through the morning mist across grey mudflats"
).split()


def _page(rng: random.Random, n: int = 400) -> str:
    return " ".join(rng.choice(WORDS) for _ in range(n))


def _edit(rng: random.Random, page: str, exact: str, kind: int) -> str:
    at = page.index(exact)
    head, tail = page[:at], page[at + len(exact) :]
    if kind == 0:
        return "Intro paragraph added. " + head + exact + tail
    if kind == 1:
        return head.replace(" ", "\n  ", 5) + exact.replace(" ", "   ") + tail
    if kind == 2:
        return head + exact.upper() + tail + " appended footer"
    if kind == 3:
        letters = list(exact)
        spot = rng.randrange(2, len(letters) - 2)
        letters[spot] = "x" if letters[spot] != "x" else "y"
        return head + "".join(letters) + tail
    if kind == 4:
        middle = exact.split(" ")
        middle.insert(len(middle) // 2, "quietly")
        return head + " ".join(middle) + tail
    return tail + " " + head + exact


def test_reanchoring_after_edits_holds_at_least_95_percent() -> None:
    rng = random.Random(7)
    total = anchored = 0
    for case in range(240):
        page = _page(rng)
        words = page.split(" ")
        start = rng.randrange(20, len(words) - 30)
        exact = " ".join(words[start : start + rng.randint(5, 12)])
        prefix = " ".join(words[start - 6 : start])
        suffix = " ".join(words[start + len(exact.split(" ")) :][:6])
        edited = _edit(rng, page, exact, case % 6)
        total += 1
        found = anchor(edited, exact, prefix, suffix)
        if found is not None and (
            found[0].lower() == " ".join(exact.split()).lower()
            or sum(a == b for a, b in zip(found[0].lower(), exact.lower(), strict=False))
            >= 0.8 * len(exact)
            or "quietly" in found[0]
        ):
            anchored += 1
    assert anchored / total >= 0.95, (anchored, total)


def test_anchor_prefers_the_quote_whose_context_agrees() -> None:
    text = "alpha beta gamma. delta beta gamma epsilon."
    found = anchor(text, "beta gamma", prefix="delta", suffix="epsilon")
    assert found == ("beta gamma", "exact")
    assert anchor("nothing here at all", "completely different words entirely") is None


def _visible(client, headers: dict, made: dict) -> None:
    visibility = made.get("visibility") or (made.get("sync") or {}).get("visibility")
    if not visibility:
        return
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        answer = client.get(
            "/visibility/wait",
            params={"token": visibility["token"], "timeout_seconds": 10},
            headers=headers,
        )
        if answer.status_code == 200 and answer.json().get("visible"):
            return
    raise AssertionError("capture never became visible")


HIGHLIGHTS = [
    {"exact": "Kingfishers nest in burrows dug into sandy riverbanks", "note": "nesting"},
    {"exact": "the burrow tunnel can run nearly a metre deep", "note": ""},
]
PAGE = (
    "# Kingfisher field notes\n\nKingfishers nest in burrows dug into sandy riverbanks,"
    " and the burrow tunnel can run nearly a metre deep before the chamber.\n\n"
    "## Diet\n\nThey dive for minnows and sticklebacks from a low perch."
)


def test_highlights_are_retrieved_and_carry_origin_on_both_surfaces(
    region: dict[str, Any],
) -> None:
    from pheasant.mcp_server import server
    from pheasant.persistence import workspace_scope
    from pheasant.security.identity import Identity, bind_identity, reset_identity

    client, dana = region["client"], region["dana"]
    made = client.post(
        "/captures",
        json={
            "url": "https://birds.example/kingfisher",
            "title": "Kingfisher",
            "markdown": PAGE,
            "note": "for the river walk",
            "highlights": HIGHLIGHTS,
        },
        headers=dana,
    )
    assert made.status_code == 200, made.text
    item = made.json()
    _visible(client, dana, item)
    added = client.post(
        "/captures",
        json={
            "url": "https://birds.example/dipper",
            "markdown": "# Dipper\n\nDippers walk underwater along stony stream beds.",
            "origin": "added",
        },
        headers=dana,
    ).json()
    _visible(client, dana, added)

    questions = {
        "where do kingfishers nest": item["path"],
        "how deep is a kingfisher burrow tunnel": item["path"],
        "dippers walk underwater stream": added["path"],
    }
    seen: set[str] = set()
    for question, path in questions.items():
        found = client.post("/search", json={"query": question, "max_results": 5}, headers=dana)
        assert found.status_code == 200, found.text
        hits = [h for h in found.json()["results"] if h.get("relative_path") == path]
        assert hits, (question, found.json()["results"])
        hit = next((h for h in hits if h.get("highlight")), hits[0])
        assert all(h["origin"] == hit["origin"] for h in hits)
        assert hit["capture"]["url"].startswith("https://birds.example/")
        assert hit["capture"]["captured_at"]
        if path == item["path"]:
            assert hit["origin"] == "capture"
            assert hit["capture"]["note"] == "for the river walk"
            if hit.get("highlight"):
                seen.add(hit["highlight"]["exact"])
                assert hit["highlight"]["exact"] in {h["exact"] for h in HIGHLIGHTS}
        else:
            assert hit["origin"] == "added" and "highlight" not in hit

    assert seen
    with workspace_scope.pool(), workspace_scope.system():
        mcp = server.create_mcp_server(region["tools"].config)
    token = bind_identity(
        Identity(principal="dana@example.com", method="entra_token", roles=("Contributor",))
    )
    try:
        result = asyncio.run(
            mcp.call_tool(
                "search_context",
                {
                    "knowledge_base": "region",
                    "query": "where do kingfishers nest",
                    "max_results": 5,
                },
            )
        )
    finally:
        reset_identity(token)
    text = str(result)
    payload = json.loads(result.content[0].text)
    assert any(h.get("origin") == "capture" for h in payload["results"])
    assert "Kingfishers nest in burrows" in text and "for the river walk" in text


def test_a_payload_with_no_captured_content_is_byte_identical(
    region: dict[str, Any], monkeypatch
) -> None:
    from pheasant.services import retrieval

    client, dana = region["client"], region["dana"]

    def stable(payload: dict) -> str:
        payload = dict(payload)
        payload.pop("timings", None)
        lineage = dict(payload.get("lineage") or {})
        lineage.pop("timing", None)
        payload["lineage"] = lineage
        return json.dumps(payload, sort_keys=True)

    before = client.post("/search", json={"query": "heron notes", "max_results": 10}, headers=dana)
    assert before.status_code == 200, before.text
    assert not any("origin" in h or "capture" in h for h in before.json()["results"])
    monkeypatch.setattr(retrieval, "annotate_hits", lambda context, hits: None)
    after = client.post("/search", json={"query": "heron notes", "max_results": 10}, headers=dana)
    assert stable(before.json()) == stable(after.json())


def test_annotation_never_reorders_hits(region: dict[str, Any], monkeypatch) -> None:
    from pheasant.services import retrieval

    client, dana = region["client"], region["dana"]
    made = client.post(
        "/captures",
        json={
            "url": "https://birds.example/heron",
            "markdown": "# Heron\n\nHerons stalk fish.",
            "highlights": [{"exact": "Herons stalk fish"}],
        },
        headers=dana,
    ).json()
    _visible(client, dana, made)
    query = {"query": "herons stalk fish", "max_results": 10}
    annotated = client.post("/search", json=query, headers=dana).json()["results"]
    monkeypatch.setattr(retrieval, "annotate_hits", lambda context, hits: None)
    plain = client.post("/search", json=query, headers=dana).json()["results"]
    assert [h.get("node_id") or h.get("id") for h in annotated] == [
        h.get("node_id") or h.get("id") for h in plain
    ]
    assert [h.get("score") for h in annotated] == [h.get("score") for h in plain]
    assert any(h.get("highlight") for h in annotated)


def test_a_resave_without_marks_keeps_the_highlights_that_still_anchor(
    region: dict[str, Any],
) -> None:
    client, dana = region["client"], region["dana"]
    body = {
        "url": "https://birds.example/tern",
        "markdown": "# Tern\n\nTerns migrate pole to pole each year.",
    }
    first = client.post(
        "/captures",
        json={
            **body,
            "highlights": [{"exact": "migrate pole to pole"}, {"exact": "absent words here"}],
        },
        headers=dana,
    ).json()
    second = client.post(
        "/captures",
        json={
            **body,
            "markdown": "# Tern\n\nArctic terns   migrate POLE to pole each year, banded.",
        },
        headers=dana,
    ).json()
    assert second["capture_id"] == first["capture_id"]
    held = client.get(f"/captures/{first['capture_id']}", headers=dana).json()
    assert [m["exact"].lower() for m in held["highlight_items"]] == ["migrate pole to pole"]
    assert KB
