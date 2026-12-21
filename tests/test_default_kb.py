from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("cryptography")

from tests.test_private_visibility import KB, region  # noqa: E402, F401


def test_each_person_has_a_default_kb_that_uploads_use(region: dict[str, Any]) -> None:  # noqa: F811
    client = region["client"]
    unset = client.get("/me/default-knowledge-base", headers=region["dana"])
    assert unset.status_code == 200, unset.text
    assert unset.json()["set"] is False and unset.json()["falls_back_to"] == "region"
    chosen = client.put(
        "/me/default-knowledge-base", json={"knowledge_base": KB}, headers=region["dana"]
    )
    assert chosen.status_code == 200, chosen.text
    assert chosen.json()["knowledge_base"] == KB and chosen.json()["visibility"] == "private"
    other = client.get("/me/default-knowledge-base", headers=region["eve"]).json()
    assert other["set"] is False
    refused = client.put(
        "/me/default-knowledge-base", json={"knowledge_base": KB}, headers=region["eve"]
    )
    assert refused.status_code == 404

    submitted = client.post(
        "/ingest/submit",
        json={"documents": [{"relative_path": "later.md", "text": "# Later\n\nMarmalade.\n"}]},
        headers=region["dana"],
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["knowledge_base"] == KB


def test_a_reader_captures_into_the_private_kb_they_own(region: dict[str, Any]) -> None:  # noqa: F811
    from pheasant.security.authorization import allowed
    from pheasant.security.identity import Identity, bind_identity, reset_identity
    from pheasant.services import ServiceContext, default_kb, ingestion, kb_scope

    state = region["state"]
    state.execute(
        "UPDATE knowledge_base_lifecycle SET owner='eve@example.com' WHERE kb_id=?", (KB,)
    )
    kb_scope.invalidate()
    tools = region["tools"]
    context = ServiceContext(config=tools.config, state=state, searcher=None, graph=None)
    token = bind_identity(
        Identity(principal="eve@example.com", method="entra_token", roles=("Reader",))
    )
    try:
        assert not allowed("sources.manage")
        default_kb.set_default(context, default_kb.DefaultRequest(knowledge_base=KB))
        assert ingestion.resolve_write_kb(context, None) == KB
    finally:
        reset_identity(token)
        kb_scope.invalidate()


def test_the_mcp_tool_matches_http(region: dict[str, Any]) -> None:  # noqa: F811
    from pheasant.mcp_server.profiles import AGENT_CORE_TOOLS
    from pheasant.security.permissions import MCP_PERMISSIONS

    assert {"default_knowledge_base", "set_visibility"} <= set(AGENT_CORE_TOOLS)
    assert MCP_PERMISSIONS["default_knowledge_base"] == "knowledge.use"
