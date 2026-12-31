from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from pheasant.config.schema import PheasantConfig  # noqa: E402
from pheasant.mcp_server import front_door, kb_endpoints, profiles, tool_finder  # noqa: E402
from pheasant.services import kb_scope  # noqa: E402
from tests.test_mcp_catalog_budget import build, size  # noqa: E402
from tests.test_mcp_profiles import _endpoint_server, names, region, rpc  # noqa: E402, F401

SHORT_CEILING = 6_500
FOUND_CEILING = 4_500
SAID = json.loads((Path(__file__).parent / "fixtures" / "tool_requests.json").read_text("utf-8"))
SHORT = {*front_door.EVERYDAY, *front_door.DOORS}


def short_list(mcp, profile: str | None = None) -> list:
    async def run():
        with profiles.serving(profile), front_door.short():
            return await mcp.list_tools()

    return asyncio.run(run())


def through(mcp, tool: str, arguments: dict, profile: str | None = None):
    async def run():
        with profiles.serving(profile), front_door.short():
            return await mcp.call_tool(tool, arguments)

    return asyncio.run(run())


def found(mcp, profile: str | None = None, **arguments) -> dict:
    return json.loads(through(mcp, front_door.FIND, arguments, profile).content[0].text)


def every(mcp, profile: str | None = None) -> dict:
    async def run():
        with profiles.serving(profile):
            return {tool.name: tool for tool in await mcp.list_tools()}

    return asyncio.run(run())


@pytest.mark.parametrize("profile", [None, profiles.AGENT])
def test_what_an_agent_loads_stays_small(monkeypatch, profile):
    tools = short_list(build(monkeypatch), profile)
    assert sum(size(tool) for tool in tools) <= SHORT_CEILING
    assert {tool.name for tool in tools} <= SHORT


def test_an_everyday_tool_shows_real_arguments_and_all_it_needs(monkeypatch):
    mcp = build(monkeypatch)
    whole = every(mcp)
    for tool in short_list(mcp):
        if tool.name in front_door.DOORS:
            continue
        fields = whole[tool.name].input_schema["properties"]
        shown = front_door.EVERYDAY[tool.name][1]
        assert set(shown) <= set(fields), tool.name
        assert set(tool.input_schema.get("required") or []) <= set(shown), tool.name
        assert tool.annotations == whole[tool.name].annotations
        left = set(fields) - set(shown) - tool_finder.HIDDEN
        assert ("more options" in tool.description) == bool(left), tool.name


def test_every_tool_is_found_and_says_how_to_call_it(monkeypatch):
    mcp = build(monkeypatch)
    whole = every(mcp)
    assert found(mcp)["names"] == sorted(whole)
    for name, tool in whole.items():
        [told] = found(mcp, names=[name])["tools"]
        assert told["with"] == ("use_read_tool" if tool.annotations.read_only_hint else "use_tool")
        assert told["says"] == (tool.description or "")
        assert not tool_finder.HIDDEN & set(told["arguments"]["properties"])


def test_plain_requests_find_their_tool(monkeypatch):
    mcp = build(monkeypatch)
    whole = every(mcp)
    asked = {
        said: set(wanted) & set(whole) for said, wanted in SAID.items() if set(wanted) & set(whole)
    }
    first, named = 0, 0
    for said, wanted in asked.items():
        told = found(mcp, query=said)
        assert len(json.dumps(told)) <= FOUND_CEILING, said
        shown = {one["call"].split("(")[0] for one in told["tools"]}
        first += bool(wanted & shown)
        named += bool(wanted & (shown | set(told.get("also", []))))
    assert first >= 0.88 * len(asked) and named >= 0.95 * len(asked), (first, named, len(asked))


def test_a_found_tool_runs_as_itself(monkeypatch):
    mcp, facade = _endpoint_server(monkeypatch)
    given = {"knowledge_base": "a", "source_name": "docs"}
    through(mcp, "use_tool", {"name": "sync_source", "arguments": given})
    assert facade.calls[-1][0] == "sync_source"
    through(mcp, "use_read_tool", {"name": "get_job", "arguments": '{"job_id": "j"}'})
    assert facade.calls[-1][0] == "get_job"
    through(mcp, "sync_source", given)
    assert facade.calls[-1][0] == "sync_source", "a known name still works without the doors"


@pytest.mark.parametrize(
    ("door", "call", "says"),
    [
        ("use_read_tool", {"name": "sync_source"}, "changes something: call it with use_tool"),
        ("use_tool", {"name": "sync_sorce"}, "Did you mean sync_source"),
        ("use_tool", {"name": "use_tool"}, "You have no tool use_tool"),
        ("use_tool", {"name": "sync_source"}, r"needs knowledge_base, source_name\. sync_source\("),
        ("use_read_tool", {"name": "get_job", "arguments": {"job": 1}}, "does not take job"),
        ("use_read_tool", {"name": "get_job", "arguments": [1]}, "arguments is an object"),
        ("find_tools", {"names": ["nope"]}, "You have no tool nope"),
    ],
)
def test_a_wrong_call_says_what_is_right(monkeypatch, door, call, says):
    from mcp.server.mcpserver.exceptions import ToolError

    mcp, facade = _endpoint_server(monkeypatch)
    before = len(facade.calls)
    with pytest.raises(ToolError, match=says):
        through(mcp, door, call)
    assert len(facade.calls) == before


def test_an_address_finds_only_what_it_serves(monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError

    mcp = build(monkeypatch)
    assert set(found(mcp, profiles.AGENT)["names"]) == set(every(mcp, profiles.AGENT))
    with pytest.raises(ToolError, match="no tool grant_access here"):
        through(mcp, "use_tool", {"name": "grant_access", "arguments": {}}, profiles.AGENT)
    assert not set(profiles.MY_TOOLS) & set(found(mcp)["names"])


def test_a_knowledge_base_address_still_fills_in_and_refuses(monkeypatch):
    mcp, facade = _endpoint_server(monkeypatch)
    call = {"name": "list_quality_issues", "arguments": {}}
    with kb_scope.bound("team-a"):
        through(mcp, "use_read_tool", call)
        assert "knowledge_base?" in found(mcp, query="sync a source")["tools"][0]["call"]
        with pytest.raises(Exception, match="serves 'team-a', not 'other'"):
            other = {"name": "sync_source", "arguments": {"knowledge_base": "other"}}
            other["arguments"]["source_name"] = "docs"
            through(mcp, "use_tool", other)
    assert "team-a" in (facade.calls[-1][1].get("knowledge_base"), facade.calls[-1][2])
    with kb_endpoints.serving_workspace(("a", "b")), pytest.raises(Exception, match="needs know"):
        through(mcp, "use_read_tool", call)


def test_each_address_over_http(region):  # noqa: F811
    for path in ("/mcp/", "/mcp/workspace", "/k/kb/mcp/"):
        assert names(region, path) == SHORT, path
    for path in ("/mcp/agent", "/mcp/agent/", "/mcp/workspace/agent", "/k/kb/mcp/agent"):
        assert names(region, path) <= SHORT, path
    whole = names(region, "/mcp/all")
    assert len(whole) > 150 and not whole & set(front_door.DOORS)
    for path in ("/mcp/all/", "/k/kb/mcp/all", "/mcp/workspace/all"):
        assert names(region, path) == whole, path
    assert names(region, "/mcp/agent/all") == names(region, "/mcp/workspace/agent/all")
    assert rpc(region, "/mcp/all", "tools/list", token=None)[0] == 401


def test_a_reader_neither_finds_nor_calls_what_only_an_admin_may(region):  # noqa: F811
    def call(tool, arguments, token):
        params = {"name": tool, "arguments": arguments}
        return rpc(region, "/mcp/", "tools/call", params, token=token)[1]["result"]

    reader, admin = "reader-test-token", "admin-test-token"
    everything = json.loads(call("find_tools", {}, admin)["content"][0]["text"])["names"]
    readers = json.loads(call("find_tools", {}, reader)["content"][0]["text"])["names"]
    assert "grant_access" in everything and "grant_access" not in readers
    assert set(readers) == names(region, "/mcp/all", token=reader)
    refused = call("use_tool", {"name": "grant_access", "arguments": {}}, reader)
    assert refused["isError"] and "no tool grant_access" in refused["content"][0]["text"]
    ran = call(
        "use_read_tool",
        {"name": "list_quality_issues", "arguments": {"knowledge_base": "kb"}},
        reader,
    )
    assert not ran.get("isError"), ran


def test_a_null_option_is_dropped_and_nothing_else():
    schema = {
        "properties": {
            "a": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
            "b": {"anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}]},
            "default": {"type": "string", "default": "x"},
        },
        "required": ["b"],
    }
    assert front_door.without_null_options(schema)["properties"] == {
        "a": {"type": "string"},
        "b": schema["properties"]["b"],
        "default": {"type": "string", "default": "x"},
    }


@pytest.mark.parametrize(
    ("said", "profile", "lean"),
    [
        (None, None, True),
        ("agent", "agent", True),
        ("all", None, False),
        ("agent/all", "agent", False),
        ("work", "work", False),
    ],
)
def test_stdio_lists_what_the_address_does(monkeypatch, said, profile, lean):
    from pheasant.mcp_server import server

    seen = []

    class Mcp:
        def run(self, transport):
            seen.append((transport, front_door._SHORT.get()))

    monkeypatch.setattr(
        server, "create_mcp_server", lambda config, **more: seen.append(more) or Mcp()
    )
    monkeypatch.setattr("pheasant.telemetry.interactions.configure_tracing", lambda *_: None)
    server.run_mcp_server(PheasantConfig(), profile=said)
    assert seen == [{"profile": profile} if profile else {}, ("stdio", lean)]
