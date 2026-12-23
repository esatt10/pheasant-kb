from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import pytest

from pheasant.mcp_server import kb_endpoints, profiles
from pheasant.mcp_server.tools import PheasantTools
from pheasant.security.identity import bind_identity, reset_identity
from pheasant.services import kb_scope
from pheasant.services.errors import ServiceError
from tests.test_composed_kb_reads import CAPS, _alice
from tests.test_composed_kb_reads import region as composed  # noqa: F401
from tests.test_mcp_catalog_budget import build, listed
from tests.test_packs import FILES, Region, region  # noqa: F401

pytest.importorskip("mcp")

PACK_TOOLS = {"export_knowledge_base_pack", "inspect_pack", "open_pack"}


@pytest.fixture
def tools(region: Region) -> PheasantTools:  # noqa: F811
    return PheasantTools(region.config)


def _refusal(call: Any) -> tuple[str, str]:
    with pytest.raises(ServiceError) as caught:
        call()
    return caught.value.code, str(caught.value)


def test_a_source_carries_its_setting_and_the_change_is_audited(region: Region) -> None:  # noqa: F811
    kb = region.kb("ceramics")
    source = region.folder(kb, "docs", FILES)
    headers = {"x-pheasant-knowledge-base": kb}
    part = region.call("GET", f"/knowledge-bases/{kb}")["portability"]["parts"][0]
    assert part["sharing"]["pack"]["setting"] == "auto" and part["sharing"]["pack"]["allowed"]
    assert part["sharing"]["serve"]["allowed"]

    set_to = region.call("PUT", f"/sources/{source}/sharing", json={"pack": "no"}, headers=headers)
    assert not set_to["sharing"]["pack"]["allowed"] and set_to["sharing"]["serve"]["allowed"]
    region.call("PUT", f"/sources/{source}/sharing", 422, json={"pack": "maybe"}, headers=headers)
    events = region.call("GET", "/audit?limit=50")["events"]
    assert [e for e in events if e["action"] == "source.sharing_set"]

    refused = region.call("POST", f"/knowledge-bases/{kb}/packs", 409, json={})
    assert refused["code"] == "NOTHING_TO_SHARE"

    region.engine.sync_source(source, "full")
    again = region.call("GET", f"/knowledge-bases/{kb}")["portability"]["parts"][0]
    assert again["sharing"]["pack"]["setting"] == "no", "a sync keeps the choice"


def test_a_live_source_can_never_be_allowed(region: Region) -> None:  # noqa: F811
    kb = region.kb("ceramics")
    row = {"name": f"{kb}~wire", "type": "live", "config_json": json.dumps({"name": "wire"})}
    from pheasant.services import portability

    for way in (portability.PACK, portability.SERVE):
        rule = portability.rule_for(row, way)
        assert not rule.allowed and not rule.changeable


def test_both_surfaces_preview_inspect_and_open_alike(
    region: Region,  # noqa: F811
    tools: PheasantTools,
) -> None:
    kb = region.kb("ceramics")
    region.folder(kb, "docs", FILES)
    over_http = region.call("POST", f"/knowledge-bases/{kb}/packs", json={"preview": True})
    assert tools.export_knowledge_base_pack(kb) == over_http

    _result, data = region.export(kb)
    seen = region.inspect(data)
    inline = tools.inspect_pack(content_base64=base64.b64encode(data).decode())
    assert inline == seen == tools.inspect_pack(pack=seen["digest"])

    refused = region.call("POST", "/knowledge-bases/packs/inspect?pack=" + "0" * 64, status=404)
    code, text = _refusal(lambda: tools.inspect_pack(pack="0" * 64))
    assert (refused["code"], refused["detail"]) == (code, text)

    region.open(seen["digest"], name="First")
    refused = region.call("POST", "/knowledge-bases/packs/open", 409, json={"pack": seen["digest"]})
    code, text = _refusal(lambda: tools.open_pack(seen["digest"]))
    assert code == "PACK_ALREADY_OPEN" and (refused["code"], refused["detail"]) == (code, text)


def test_an_agent_cannot_trust_a_signer_or_open_past_one(
    region: Region,  # noqa: F811
    tools: PheasantTools,
) -> None:
    kb = region.kb("ceramics")
    region.folder(kb, "docs", FILES)
    _result, data = region.export(kb)
    region.another_company()
    seen = tools.inspect_pack(content_base64=base64.b64encode(data).decode())
    assert seen["code"] == "PACK_SIGNER_UNKNOWN" and "model" not in seen
    assert seen["next"]["who"] == "an Admin, signed in"
    assert _refusal(lambda: tools.open_pack(seen["digest"]))[0] == "PACK_SIGNER_UNKNOWN"
    before = region.call("GET", "/knowledge-bases")["knowledge_bases"]
    assert {entry["id"] for entry in before} == {"ceramics", "kb"}


def test_a_damaged_and_a_hostile_file_are_refused_alike(
    region: Region,  # noqa: F811
    tools: PheasantTools,
) -> None:
    for data in (b"not a pack at all", b"\x1f\x8b" + b"0" * 4096):
        refused = region.inspect(data, 422)
        held = base64.b64encode(data).decode()
        code, text = _refusal(lambda held=held: tools.inspect_pack(content_base64=held))
        assert code in ("PACK_UNVERIFIED", "PACK_REFUSED")
        assert (refused["code"], refused["detail"]) == (code, text)


def test_the_pack_tools_are_on_the_full_url_and_not_in_the_agent_profile(monkeypatch) -> None:
    mcp = build(monkeypatch)
    assert PACK_TOOLS <= {tool.name for tool in listed(mcp)}
    assert not PACK_TOOLS & {tool.name for tool in listed(mcp, profiles.AGENT)}


def test_an_agent_bound_to_one_knowledge_base_exports_only_that_one(
    region: Region,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from pheasant.mcp_server import server

    ours, theirs = region.kb("ceramics"), region.kb("glass")
    region.folder(ours, "docs", FILES)
    region.folder(theirs, "docs", {"secret.md": "# Glass\n\nThe walrus recipe.\n"})
    mcp = server.create_mcp_server(region.config)

    async def run() -> None:
        with kb_endpoints.pinned((ours,)):
            found = await mcp.call_tool("export_knowledge_base_pack", {})
            assert ours in json.dumps(found, default=str)
            with pytest.raises(ToolError, match="KNOWLEDGE_BASE_NOT_SERVED_HERE|serves"):
                await mcp.call_tool("export_knowledge_base_pack", {"knowledge_base": theirs})

    asyncio.run(run())


def test_a_composition_is_exported_by_name_over_mcp(composed: Any) -> None:  # noqa: F811
    assert composed.compose("entra", "launch").status_code == 200
    over_http = composed.as_("entra").post(
        "/knowledge-bases/launch/packs", headers=composed.headers("entra"), json={"preview": True}
    )
    assert over_http.status_code == 200, over_http.text
    tools = PheasantTools(composed.app.state.config)
    token = bind_identity(_alice())
    capability = kb_scope.bind_capabilities({CAPS})
    try:
        told = tools.export_knowledge_base_pack("launch")
    finally:
        kb_scope.unbind_capabilities(capability)
        reset_identity(token)
    assert told["knowledge_base"] == "launch"
    assert {part["code"] for part in told["left_out"]} == {"ORIGIN_NEEDS_APPROVAL"}
    assert told == over_http.json()
