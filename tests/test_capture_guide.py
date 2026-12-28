# ruff: noqa: F811
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("pheasant_capture")

from pheasant_capture import guide  # noqa: E402

from pheasant.security.identity import Identity, bind_identity, reset_identity  # noqa: E402
from tests.test_capture_api import _sign_in, client  # noqa: E402, F401
from tests.test_entra_identity import SHARED, _bearer  # noqa: E402
from tests.test_entra_identity import tenant as tenant  # noqa: E402, F401
from tests.test_sync_rescue import site, tools  # noqa: E402, F401

ROOT = Path(__file__).resolve().parents[1]


def _steps(answer: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {step["id"]: step for step in answer["steps"]}


def test_the_guide_follows_the_persons_real_state(client, tenant) -> None:
    headers = _sign_in(client, tenant)
    first = client.get("/capture-guide", headers=headers)
    assert first.status_code == 200, first.text
    before = first.json()
    steps = _steps(before)
    assert before["signed_in"] is True and before["used"] is False
    assert steps["extension"]["done"] is True
    assert steps["first_capture"]["done"] is False and before["next"] == "first_capture"
    assert steps["agent"]["done"] is False and steps["trail"]["done"] is False
    assert steps["trail"]["state"].startswith("Off.")
    assert all(not q["ready"] for q in before["questions"] if q["area"] == "captures")
    client.post(
        "/captures",
        json={"url": "https://x.example/a", "title": "Tern colonies", "text": "Terns nest."},
        headers=headers,
    ).raise_for_status()
    client.post(
        "/trail/agent-events",
        json={
            "events": [
                {
                    "tool": "WebSearch",
                    "query": "tern migration",
                    "agent": "claude",
                    "idempotency_key": "t1",
                }
            ]
        },
        headers=headers,
    ).raise_for_status()
    client.put(
        "/trail/settings", json={"collectors": {"agent": True}}, headers=headers
    ).raise_for_status()
    after = client.get("/capture-guide", headers=headers).json()
    steps = _steps(after)
    assert after["used"] is True and after["next"] is None
    assert "Tern colonies" in steps["first_capture"]["state"]
    assert "tern migration" in steps["agent"]["state"]
    assert "On for agent" in steps["trail"]["state"]
    ready = [q["text"] for q in after["questions"] if q["ready"]]
    assert any("Tern colonies" in text for text in ready)
    assert any("tern migration" in text for text in ready)


def test_a_shared_token_is_told_to_sign_in_rather_than_refused(client, tenant) -> None:
    answer = client.get("/capture-guide", headers=_bearer(SHARED))
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["signed_in"] is False and [s["id"] for s in body["steps"]] == ["sign_in"]
    assert client.get("/captures", headers=_bearer(SHARED)).status_code == 401


def test_what_this_region_has_off_is_never_offered(tools) -> None:
    config = tools.services.config
    config.server.mcp.transports = {"stdio": True, "streamable_http": False}
    token = bind_identity(
        Identity(principal="dana@example.com", method="entra_token", roles=("Contributor",))
    )
    try:
        answer = guide.capture_guide(tools.services, region_url="https://kb.example")
    finally:
        reset_identity(token)
    steps = _steps(answer)
    assert steps["extension"]["available"] is False and steps["extension"]["commands"] == []
    assert "sign-in is off" in steps["extension"]["state"]
    assert steps["agent"]["available"] is False and steps["agent"]["commands"] == []
    assert answer["next"] == "first_capture"
    assert answer["extension"]["store_listing"] is None
    assert "does not report the pages you only browse" in steps["trail"]["state"]


def test_a_person_who_cannot_save_is_told_why(tools) -> None:
    token = bind_identity(
        Identity(principal="rae@example.com", method="entra_token", roles=("Reader",))
    )
    try:
        answer = guide.capture_guide(tools.services)
    finally:
        reset_identity(token)
    step = _steps(answer)["first_capture"]
    assert step["available"] is False and step["state"].startswith("You cannot save here yet")


def test_the_mcp_tool_answers_what_the_http_route_answers(tools) -> None:
    import asyncio
    import json

    from pheasant.mcp_server import server

    mcp = server.create_mcp_server(tools.services.config)
    listed = {t.name: t for t in asyncio.run(mcp.list_tools())}
    described = listed["get_capture_guide"].description
    assert "Call this whenever someone asks how to use" in described
    raw = str(asyncio.run(mcp.call_tool("get_capture_guide", {})))
    direct = guide.capture_guide(tools.services)
    assert [s["id"] for s in direct["steps"]] == ["extension", "first_capture", "agent", "trail"]
    for step in direct["steps"]:
        assert step["title"] in raw or json.dumps(step["title"]) in raw


def test_every_command_the_guide_gives_names_something_in_the_repository() -> None:
    commands = [command for _, command in guide.BUILD]
    assert "node extensions/capture/browser/build.mjs" in commands
    assert (ROOT / "extensions/capture/browser/build.mjs").is_file()
    source = (ROOT / "extensions/capture/src/pheasant_capture/guide.py").read_text(encoding="utf-8")
    assert "claude plugin marketplace add ./" in source
    assert (ROOT / ".claude-plugin/marketplace.json").is_file()
    assert "claude plugin install pheasant-kb@pheasant" in source
    build = (ROOT / "extensions/capture/browser/build.mjs").read_text(encoding="utf-8")
    assert '"dist", out' in build and 'out: "chromium"' in build and 'out: "firefox"' in build
    background = (ROOT / "extensions/capture/browser/src/background.mjs").read_text(
        encoding="utf-8"
    )
    assert not re.search(r"trail/events", background), "the extension reports browsing now"
    tracked = subprocess.run(
        ["git", "ls-files", "extensions/capture/browser/dist"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert tracked.stdout.strip() == "", "the guide says to build it"
