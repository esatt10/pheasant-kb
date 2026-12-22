# ruff: noqa: F811
from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("pheasant_capture")

from tests.test_private_visibility import region  # noqa: E402, F401

GATEWAY = (
    "<html><body><article><h1>Gateway credentials</h1><p>The gateway rotates credentials "
    "nightly so the gateway credentials never outlive a day.</p></article></body></html>"
)
COOKING = "Banana bread needs ripe bananas, flour, butter and a slow oven."


def _switch_on(client, headers: dict, **extra: Any) -> dict:
    answer = client.put(
        "/trail/settings",
        json={"collectors": {"extension": True}, "threshold": 0.2, **extra},
        headers=headers,
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


def _batch(client, headers: dict, events: list[dict], origin: str = "extension") -> Any:
    return client.post("/trail/events", json={"origin": origin, "events": events}, headers=headers)


def _wait_visible(client, headers: dict, visibility: dict) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        seen = client.get(
            "/visibility/wait",
            params={"token": visibility["token"], "timeout_seconds": 10},
            headers=headers,
        )
        if seen.status_code == 200 and seen.json()["visible"]:
            return
    raise AssertionError("trail upload never became visible")


def test_the_trail_end_to_end(region: dict[str, Any]) -> None:
    client, dana = region["client"], region["dana"]
    off = _batch(client, dana, [{"url": "https://docs.example/gateway", "html": GATEWAY}])
    assert off.status_code == 200, off.text
    assert off.json()["stored"] == [] and off.json()["dropped"][0]["reason"] == "collector_off"
    assert client.get("/trail", headers=dana).json()["events"] == []

    settings = _switch_on(client, dana)
    assert settings["changed"] == ["collectors", "threshold"]
    audited = region["state"].rows(
        "SELECT COUNT(*) AS n FROM audit_events WHERE action=?", ("trail.settings_changed",)
    )
    assert int(audited[0]["n"]) == 1

    now = time.time()
    events = [
        {
            "id": "e1",
            "url": "https://docs.example/gateway",
            "title": "Gateway credentials",
            "html": GATEWAY,
            "at": now,
            "dwell_ms": 40000,
        },
        {
            "id": "e2",
            "url": "https://food.example/banana",
            "title": "Banana bread",
            "text": COOKING,
            "at": now + 30,
        },
        {"id": "e3", "url": "https://www.chase.com/account", "title": "Account", "at": now + 40},
        {
            "id": "e4",
            "url": "https://news.example/x",
            "at": now + 50,
            "signals": {"device": {"keep": False, "reason": "short_dwell"}},
        },
    ]
    made = _batch(client, dana, events)
    assert made.status_code == 200, made.text
    body = made.json()
    assert {d["index"]: (d["gate"], d["reason"]) for d in body["dropped"]} == {
        2: (0, "preset:banking"),
        3: (1, "device:short_dwell"),
    }
    stored = {s["index"]: s for s in body["stored"]}
    kept, candidate = stored[0], stored[1]
    assert kept["decision"] == "kept" and kept["capture_id"], kept
    assert kept["signals"]["relevance"]["kb_documents"] > 0
    assert candidate["decision"] == "candidate" and candidate["capture_id"] is None
    assert kept["session_id"] == candidate["session_id"] or candidate["score"] < kept["score"]

    capture = client.get(f"/captures/{kept['capture_id']}", headers=dana).json()
    assert capture["origin"] == "trail"
    assert capture["path"].startswith(f"trail/{time.strftime('%Y-%m-%d', time.gmtime(now))}/")
    assert kept["session_id"] in capture["path"]

    again = _batch(client, dana, events).json()
    assert all(s.get("duplicate") for s in again["stored"])
    assert client.get("/trail", headers=dana).json()["count"] == 2

    listed = client.get("/trail", params={"site": "docs.example"}, headers=dana).json()
    assert [e["event_id"] for e in listed["events"]] == [kept["event_id"]]
    assert listed["events"][0]["score"] == kept["score"]
    grouped = client.get("/trail/sessions", headers=dana).json()
    assert any(
        kept["event_id"] in {e["event_id"] for e in s["uploads"]} for s in grouped["sessions"]
    )

    _wait_visible(client, dana, capture["visibility"])
    found = client.post(
        "/search", json={"query": "gateway rotates credentials nightly"}, headers=dana
    ).json()["results"]
    trail_hits = [h for h in found if h.get("origin") == "trail"]
    assert trail_hits and trail_hits[0]["trail"]["sessions"] == [kept["session_id"]]
    assert trail_hits[0]["trail"]["last_read_at"]

    plain = client.post("/search", json={"query": "banana bread flour"}, headers=dana).json()
    assert not any(h.get("type") == "trail_item" for h in plain["results"])
    with_trail = client.post(
        "/search", json={"query": "banana bread flour", "include_trail": True}, headers=dana
    ).json()
    unkept = [h for h in with_trail["results"] if h.get("type") == "trail_item"]
    assert unkept and unkept[0]["origin"] == "trail" and unkept[0]["stored"] is False

    removed = client.post(f"/trail/{kept['event_id']}/remove", headers=dana)
    assert removed.status_code == 200, removed.text
    assert removed.json()["decision"] == "noise" and removed.json()["removed"]["uploads"] == 1


def test_refusals_are_exact(region: dict[str, Any]) -> None:
    client, dana = region["client"], region["dana"]
    unknown = _batch(client, dana, [{"url": "https://a.example"}], origin="carrier-pigeon")
    assert unknown.status_code == 422 and "origin is one of" in unknown.json()["detail"]
    many = _batch(client, dana, [{"url": f"https://a.example/{n}"} for n in range(501)])
    assert many.status_code == 422 and "at most 500" in many.json()["detail"]
    bad = client.put("/trail/settings", json={"collectors": {"camera": True}}, headers=dana)
    assert bad.status_code == 422
    assert client.post("/trail/te_nothing/remove", headers=dana).status_code == 404
    assert client.delete("/trail", headers=dana).status_code == 422


def test_mcp_mirrors_http_and_trail_note_passes_the_gates(region: dict[str, Any]) -> None:
    from pheasant.mcp_server import server
    from pheasant.persistence import workspace_scope
    from pheasant.security.identity import Identity, bind_identity, reset_identity

    client, dana = region["client"], region["dana"]
    with workspace_scope.pool(), workspace_scope.system():
        mcp = server.create_mcp_server(region["tools"].config)
    token = bind_identity(
        Identity(principal="dana@example.com", method="entra_token", roles=("Contributor",))
    )
    try:

        def run(name: str, args: dict) -> Any:
            with workspace_scope.as_principal("dana@example.com"):
                return asyncio.run(mcp.call_tool(name, args))

        off = str(run("trail_note", {"url": "https://docs.example/n", "agent": "harness"}))
        assert "collector_off" in off
        run("trail_settings", {"settings": {"collectors": {"agent": True}, "threshold": 0.2}})
        noted = str(
            run(
                "trail_note",
                {
                    "url": "https://docs.example/n",
                    "agent": "harness",
                    "task": "t1",
                    "text": "The gateway rotates credentials nightly.",
                },
            )
        )
        assert "harness" in noted and "collector_off" not in noted
    finally:
        reset_identity(token)
    http = client.get("/trail", headers=dana).json()
    token = bind_identity(
        Identity(principal="dana@example.com", method="entra_token", roles=("Contributor",))
    )
    try:
        with workspace_scope.as_principal("dana@example.com"):
            listed = str(asyncio.run(mcp.call_tool("list_trail", {})))
    finally:
        reset_identity(token)
    assert http["events"] and all(e["event_id"] in listed for e in http["events"])
    assert http["events"][0]["origin"] == "agent" and http["events"][0]["task"] == "t1"
