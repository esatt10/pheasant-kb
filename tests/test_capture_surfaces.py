# ruff: noqa: F811
from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("pheasant_capture")

from tests.test_private_visibility import KB, region  # noqa: E402, F401


def test_a_reader_captures_into_their_private_default_kb(region: dict[str, Any]) -> None:
    from pheasant.services import kb_scope

    client, state = region["client"], region["state"]
    state.execute(
        "UPDATE knowledge_base_lifecycle SET owner='eve@example.com' WHERE kb_id=?", (KB,)
    )
    kb_scope.invalidate()
    chosen = client.put(
        "/me/default-knowledge-base", json={"knowledge_base": KB}, headers=region["eve"]
    )
    assert chosen.status_code == 200, chosen.text
    made = client.post(
        "/captures",
        json={"url": "https://eve.example/a", "markdown": "# Ibis\n\nIbis notes."},
        headers=region["eve"],
    )
    assert made.status_code == 200, made.text
    item = made.json()
    assert item["knowledge_base"] == KB and item["private"] is True
    assert client.get(f"/captures/{item['capture_id']}", headers=region["dana"]).status_code == 404
    gone = client.delete(f"/captures/{item['capture_id']}", headers=region["eve"])
    assert gone.status_code == 200, gone.text
    kb_scope.invalidate()


def test_a_shared_capture_can_be_marked_private_and_back(region: dict[str, Any]) -> None:
    client = region["client"]
    made = client.post(
        "/captures",
        json={"url": "https://dana.example/b", "text": "Heron notes", "private": True},
        headers=region["dana"],
    )
    assert made.status_code == 200, made.text
    item = made.json()
    assert item["knowledge_base"] == "region" and item["private"] is True
    shared = client.patch(
        f"/captures/{item['capture_id']}", json={"private": False}, headers=region["dana"]
    )
    assert shared.status_code == 200, shared.text
    assert shared.json()["private"] is False
    events = region["state"].rows(
        "SELECT COUNT(*) AS n FROM audit_events WHERE action=?", ("document.visibility_changed",)
    )
    assert int(events[0]["n"]) >= 2
    refused = client.post(
        "/captures", json={"url": "https://x.example", "text": "y"}, headers=region["eve"]
    )
    assert refused.status_code == 403


def test_http_and_mcp_answer_alike(region: dict[str, Any]) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from pheasant.mcp_server import server
    from pheasant.security.identity import Identity, bind_identity, reset_identity

    client = region["client"]
    made = client.post(
        "/captures",
        json={"url": "https://dana.example/c", "markdown": "# Egret"},
        headers=region["dana"],
    ).json()
    http_list = client.get("/captures", headers=region["dana"]).json()
    http_bad = client.post(
        "/captures", json={"url": "ftp://bad", "text": "y"}, headers=region["dana"]
    ).json()["detail"]
    from pheasant.persistence import workspace_scope

    with workspace_scope.pool(), workspace_scope.system():
        mcp = server.create_mcp_server(region["tools"].config)
    token = bind_identity(
        Identity(principal="dana@example.com", method="entra_token", roles=("Contributor",))
    )
    try:

        async def run(name: str, args: dict) -> Any:
            return await mcp.call_tool(name, args)

        listed = asyncio.run(run("list_captures", {}))
        text = str(listed)
        assert made["capture_id"] in text
        assert all(c["capture_id"] in text for c in http_list["captures"])
        with pytest.raises(ToolError) as refused:
            asyncio.run(run("capture_page", {"url": "ftp://bad", "text": "y"}))
        assert http_bad in str(refused.value)
        got = str(asyncio.run(run("get_capture", {"capture_id": made["capture_id"]})))
        assert "Egret" not in got or made["path"] in got
        added = str(
            asyncio.run(run("add_page", {"url": "https://dana.example/c", "markdown": "# Egret"}))
        )
        assert made["capture_id"] in added
    finally:
        reset_identity(token)
