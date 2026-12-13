"""`/mcp/agent` and `/mcp/<extension>`: fixed subsets of one MCP server.

`/mcp` is public API and must not change (rule 8), so every assertion about a
profile is made beside the same assertion about `/mcp`. The HTTP tests go
through the mounted app with a real token guard and the SDK's own transport,
because a profile is chosen by the URL and nothing else.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")

from fastapi.testclient import TestClient  # noqa: E402

from pheasant import extensions  # noqa: E402
from pheasant.api.app import create_app  # noqa: E402
from pheasant.config.schema import PheasantConfig  # noqa: E402
from pheasant.extensions import Extension, Skill  # noqa: E402
from pheasant.mcp_client.agents import agent_mcp_config  # noqa: E402
from pheasant.mcp_server import kb_endpoints, profiles, server, skills  # noqa: E402
from pheasant.security.authorization import ROLE_PERMISSIONS  # noqa: E402
from pheasant.security.permissions import MCP_PERMISSIONS  # noqa: E402
from pheasant.services import kb_scope  # noqa: E402
from tests.test_mcp_catalog_budget import build, listed  # noqa: E402

ROOT = Path(__file__).parents[1]


def nominated() -> set[str]:
    return {
        name
        for extension in extensions.installed_extensions()
        for name in extension.mcp_profiles.get(profiles.AGENT, ())
    }


# -- what each URL lists --------------------------------------------------------


def test_the_agent_url_is_the_core_list_plus_what_extensions_nominate(monkeypatch):
    mcp = build(monkeypatch)
    agent = {tool.name for tool in listed(mcp, profiles.AGENT)}
    assert agent == set(profiles.AGENT_CORE_TOOLS) | nominated()
    assert len(profiles.AGENT_CORE_TOOLS) == 36
    assert agent < {tool.name for tool in listed(mcp)}, "a profile only narrows /mcp"


def test_each_extension_url_serves_its_tools_and_the_core_minimum(monkeypatch):
    mcp = build(monkeypatch)
    for extension in extensions.installed_extensions():
        served = {tool.name for tool in listed(mcp, extension.id)}
        assert served == set(extension.mcp_permissions) | set(profiles.EXTENSION_CORE_TOOLS)
        assert mcp.pheasant_profiles[extension.id].path == f"/mcp/{extension.id}"


def test_the_full_url_is_unchanged_by_profiles(monkeypatch):
    mcp = build(monkeypatch)
    every = {tool.name for tool in mcp._tool_manager.list_tools()}
    assert {tool.name for tool in listed(mcp)} == every


def test_a_stdio_server_can_pin_a_profile(monkeypatch):
    mcp = build(monkeypatch, profile=profiles.AGENT)
    assert {tool.name for tool in listed(mcp)} == set(profiles.AGENT_CORE_TOOLS) | nominated()
    with pytest.raises(RuntimeError, match="Unknown MCP profile"):
        build(monkeypatch, profile="nonsense")


def test_a_tool_outside_the_profile_is_refused_with_where_it_is(monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError

    mcp = build(monkeypatch)

    async def call():
        with profiles.serving(profiles.AGENT):
            await mcp.call_tool("grant_access", {})

    with pytest.raises(ToolError, match=r"grant_access is not served at /mcp/agent; connect /mcp"):
        asyncio.run(call())
    for extension in extensions.installed_extensions():
        hidden = sorted(set(extension.mcp_permissions) - nominated())[0]

        async def extension_call(name=hidden):
            with profiles.serving(profiles.AGENT):
                await mcp.call_tool(name, {})

        with pytest.raises(ToolError, match=f"or /mcp/{extension.id}"):
            asyncio.run(extension_call())


# -- refusals at startup ----------------------------------------------------------


def test_a_profile_naming_an_unregistered_tool_refuses_startup(monkeypatch):
    monkeypatch.setattr(profiles, "AGENT_CORE_TOOLS", (*profiles.AGENT_CORE_TOOLS, "no_such"))
    with pytest.raises(RuntimeError, match=r"not registered: \['no_such'\]"):
        build(monkeypatch)


def _discover(monkeypatch, extension):
    entry = SimpleNamespace(name=extension.id, load=lambda: lambda: extension)
    monkeypatch.setattr(extensions, "entry_points", lambda **_: [entry])
    return extensions.installed_extensions.__wrapped__()


def test_an_extension_may_only_join_core_profiles_with_its_own_tools(monkeypatch):
    own = {"example_tool": "knowledge.use"}
    with pytest.raises(RuntimeError, match="Unknown MCP profile 'admin'"):
        _discover(
            monkeypatch,
            Extension("example", 1, mcp_permissions=own, mcp_profiles={"admin": ("example_tool",)}),
        )
    with pytest.raises(RuntimeError, match=r"does not declare: \['search_context'\]"):
        _discover(
            monkeypatch,
            Extension(
                "example", 1, mcp_permissions=own, mcp_profiles={"agent": ("search_context",)}
            ),
        )
    accepted = _discover(
        monkeypatch,
        Extension("example", 1, mcp_permissions=own, mcp_profiles={"agent": ("example_tool",)}),
    )
    assert accepted[0].mcp_profiles == {"agent": ("example_tool",)}


def test_an_extension_id_cannot_take_a_reserved_path(monkeypatch):
    reserved = Extension("info", 1, register_mcp=lambda *_: None)
    monkeypatch.setattr(profiles, "installed_extensions", lambda: (reserved,))
    with pytest.raises(RuntimeError, match="reserved MCP path"):
        profiles.profiles()


def test_skill_names_are_checked(monkeypatch):
    with pytest.raises(RuntimeError, match="Invalid skill name"):
        _discover(monkeypatch, Extension("example", 1, skills=(Skill("Bad Name", "x", "y"),)))


# -- skills -------------------------------------------------------------------------


def test_every_repository_skill_is_served_byte_for_byte(monkeypatch):
    mcp = build(monkeypatch)

    async def read_all():
        served = {str(r.uri): r for r in await mcp.list_resources()}
        out = {}
        for path in sorted((ROOT / ".agents/skills").glob("*/SKILL.md")):
            uri = f"skill://pheasant/{path.parent.name}/SKILL.md"
            assert uri in served, uri
            assert served[uri].mime_type == skills.MIME_TYPE
            assert served[uri].description == skills.frontmatter(path.read_text())["description"]
            out[path] = list(await mcp.read_resource(uri))[0].content
        return out

    contents = asyncio.run(read_all())
    assert len(contents) >= 4
    for path, text in contents.items():
        assert text == path.read_text(encoding="utf-8"), path


def test_each_installed_extension_serves_its_skill(monkeypatch):
    mcp = build(monkeypatch)

    async def uris():
        return {str(r.uri) for r in await mcp.list_resources()}

    served = asyncio.run(uris())
    declared = [
        (extension.id, skill)
        for extension in extensions.installed_extensions()
        for skill in extension.skills
    ]
    for owner, skill in declared:
        assert f"skill://{owner}/{skill.name}/SKILL.md" in served
        meta = skills.frontmatter(skill.read())
        assert meta["name"] == skill.name and meta["description"], skill
    if any(e.id == "harness" for e in extensions.installed_extensions()):
        assert "skill://harness/pheasant-harness/SKILL.md" in served


def test_skills_are_readable_by_a_reader():
    assert MCP_PERMISSIONS["skill_resource"] in ROLE_PERMISSIONS["Reader"]


# -- over HTTP: the URL picks the profile ------------------------------------------


def _config(tmp_path: Path) -> PheasantConfig:
    for name in ("ws", "state", "exports"):
        (tmp_path / name).mkdir(exist_ok=True)
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "kb",
                "defaults": "standalone",
                "workspace_root": str(tmp_path / "ws"),
                "state_path": str(tmp_path / "state"),
                "exports_path": str(tmp_path / "exports"),
            },
            "security": {
                "api_auth": {
                    "token_env": "PHEASANT_API_TOKEN",
                    "role_tokens": {"READER_TEST_TOKEN": "Reader"},
                }
            },
            "sources": [],
        }
    )
    config.artifacts.index_on_save = False
    return config


@pytest.fixture
def region(tmp_path, monkeypatch):
    monkeypatch.setenv("PHEASANT_API_TOKEN", "admin-test-token")
    monkeypatch.setenv("READER_TEST_TOKEN", "reader-test-token")
    app = create_app(_config(tmp_path), config_path=str(tmp_path / "pheasant.yaml"))
    with TestClient(app) as client:
        yield client
    app.state.engine.close()


def rpc(client, path, method, params=None, *, token="admin-test-token", host="127.0.0.1:8765"):
    headers = {"accept": "application/json, text/event-stream", "host": host}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    response = client.post(
        path,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers=headers,
    )
    if response.status_code != 200:
        return response.status_code, response.text
    body = response.text
    if "data:" in body:
        body = next(line[5:].strip() for line in body.splitlines() if line.startswith("data:"))
    return 200, json.loads(body)


def names(client, path, token="admin-test-token") -> set[str]:
    status, body = rpc(client, path, "tools/list", token=token)
    assert status == 200, body
    return {tool["name"] for tool in body["result"]["tools"]}


def test_each_url_lists_its_profile_over_http(region):
    full = names(region, "/mcp/")
    for path in ("/mcp/agent", "/mcp/agent/"):
        assert names(region, path) == set(profiles.AGENT_CORE_TOOLS) | nominated(), path
    for extension in extensions.installed_extensions():
        expected = set(extension.mcp_permissions) | set(profiles.EXTENSION_CORE_TOOLS)
        assert names(region, f"/mcp/{extension.id}") == expected
    assert names(region, "/mcp/") == full, "a profile request leaves /mcp as it was"
    assert len(full) > len(names(region, "/mcp/agent"))


def test_role_filtering_still_applies_on_a_profile(region):
    reader_agent = names(region, "/mcp/agent", token="reader-test-token")
    reader_full = names(region, "/mcp/", token="reader-test-token")
    assert reader_agent == names(region, "/mcp/agent") & reader_full
    assert "add_source" not in reader_agent and "search_context" in reader_agent


def test_a_profile_url_needs_the_same_token_and_host(region):
    assert rpc(region, "/mcp/agent", "tools/list", token=None)[0] == 401
    assert rpc(region, "/mcp/agent", "tools/list", token="wrong")[0] == 401
    assert rpc(region, "/mcp/agent", "tools/list", host="evil.example:8765")[0] == 421


def test_calling_outside_the_profile_over_http_says_where_the_tool_is(region):
    status, body = rpc(region, "/mcp/agent", "tools/call", {"name": "list_access", "arguments": {}})
    assert status == 200
    assert body["result"]["isError"] is True
    assert "list_access is not served at /mcp/agent; connect /mcp" in json.dumps(body)


def test_tools_list_is_marked_private_to_the_caller(region):
    """Freshness hints are 2026-07-28 vocabulary, so the request speaks that revision.

    The list depends on who asks (role filtering), so a shared cache must not
    hand one caller's list to another: the scope is ``private``.
    """

    version = "2026-07-28"
    response = region.post(
        "/mcp/agent",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/list",
            "params": {
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": version,
                    "io.modelcontextprotocol/clientCapabilities": {},
                }
            },
        },
        headers={
            "accept": "application/json, text/event-stream",
            "host": "127.0.0.1:8765",
            "Authorization": "Bearer admin-test-token",
            "MCP-Protocol-Version": version,
            "Mcp-Method": "tools/list",
        },
    )
    assert response.status_code == 200, response.text
    text = response.text
    if "data:" in text:
        text = next(line[5:].strip() for line in text.splitlines() if line.startswith("data:"))
    result = json.loads(text)["result"]
    assert result["cacheScope"] == "private"
    assert result["ttlMs"] > 0
    assert {tool["name"] for tool in result["tools"]} == names(region, "/mcp/agent")


def test_a_skill_reads_back_over_http(region):
    status, body = rpc(region, "/mcp/agent", "resources/list", token="reader-test-token")
    assert status == 200
    uris = {item["uri"] for item in body["result"]["resources"]}
    assert "skill://pheasant/pheasant-ingest/SKILL.md" in uris
    status, body = rpc(
        region,
        "/mcp/agent",
        "resources/read",
        {"uri": "skill://pheasant/pheasant-ingest/SKILL.md"},
        token="reader-test-token",
    )
    assert status == 200
    text = body["result"]["contents"][0]["text"]
    assert text == (ROOT / ".agents/skills/pheasant-ingest/SKILL.md").read_text(encoding="utf-8")


def test_mcp_info_lists_the_profile_urls(region):
    info = region.get("/mcp/info", headers={"Authorization": "Bearer admin-test-token"}).json()
    by_name = {profile["name"]: profile for profile in info["profiles"]}
    assert by_name[profiles.AGENT]["url"].endswith("/mcp/agent")
    assert by_name[profiles.AGENT]["tools"] == len(profiles.AGENT_CORE_TOOLS) + len(nominated())
    assert by_name[profiles.AGENT]["stdio_args"] == ["--profile", "agent"]
    assert set(by_name) == {profiles.AGENT} | {
        e.id for e in extensions.installed_extensions() if e.register_mcp
    }
    assert info["streamable_http_url"].endswith("/mcp"), "the full URL is still the one advertised"


# -- one knowledge base, a selection, or the workspace -------------------------------


class _Recorder:
    """A facade that remembers each call and the knowledge base it ran in."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, kwargs, kb_scope.requested(), kb_scope.across()))
            return {"ok": True}

        return call


def _endpoint_server(monkeypatch):
    facade = _Recorder()
    monkeypatch.setattr(server, "create_mcp_tools", lambda config, vector=None: facade)
    return server.create_mcp_server(PheasantConfig()), facade


def _schemas(mcp) -> dict[str, dict]:
    return {tool.name: tool.input_schema for tool in listed(mcp)}


def test_workspace_is_a_reserved_profile_name():
    assert kb_endpoints.WORKSPACE in profiles.RESERVED


def test_the_region_url_still_needs_knowledge_base_where_it_did(monkeypatch):
    mcp, _ = _endpoint_server(monkeypatch)
    schemas = _schemas(mcp)
    assert "knowledge_base" in schemas["register_source"].get("required", [])
    assert kb_endpoints.current() is None


def test_a_knowledge_base_url_fills_in_its_knowledge_base(monkeypatch):
    mcp, facade = _endpoint_server(monkeypatch)
    base = mcp.instructions

    async def run():
        with kb_scope.bound("team-a"):
            schemas = {tool.name: tool.input_schema for tool in await mcp.list_tools()}
            assert "knowledge_base" not in schemas["register_source"].get("required", [])
            assert mcp.instructions.startswith("This URL serves the knowledge base 'team-a'")
            assert mcp.instructions.endswith(base)
            await mcp.call_tool("list_sources", {})
            with pytest.raises(Exception, match="serves 'team-a', not 'other'"):
                await mcp.call_tool("list_sources", {"knowledge_base": "other"})

    asyncio.run(run())
    name, kwargs, bound, _across = facade.calls[-1]
    assert name == "list_sources" and "team-a" in (kwargs.get("knowledge_base"), bound)
    assert mcp.instructions == base, "outside an endpoint the instructions are the region's"


def test_the_workspace_url_makes_a_call_name_its_knowledge_base(monkeypatch):
    mcp, facade = _endpoint_server(monkeypatch)

    async def run():
        with kb_endpoints.serving_workspace(()):
            assert mcp.instructions.startswith("This URL serves the workspace")
            with pytest.raises(Exception, match="acts on one knowledge base"):
                await mcp.call_tool("list_sources", {})
            await mcp.call_tool("list_sources", {"knowledge_base": "x"})
            assert facade.calls[-1][0] == "list_sources"
            await mcp.call_tool("get_job", {"job_id": "j"})
            assert facade.calls[-1][0] == "get_job", "a tool with no knowledge base passes"
        with kb_endpoints.serving_workspace(("a", "b")):
            with pytest.raises(Exception, match="serves 'a', 'b', not 'c'"):
                await mcp.call_tool("list_sources", {"knowledge_base": "c"})
        with kb_endpoints.serving_workspace(("a",)):
            await mcp.call_tool("list_sources", {})

    asyncio.run(run())
    assert "a" in (facade.calls[-1][1].get("knowledge_base"), facade.calls[-1][2])


def test_the_workspace_url_searches_across_when_no_knowledge_base_is_named(monkeypatch):
    mcp, facade = _endpoint_server(monkeypatch)

    async def run():
        with kb_endpoints.serving_workspace(("a", "b")):
            schemas = {tool.name: tool.input_schema for tool in await mcp.list_tools()}
            assert "knowledge_base" not in schemas["search_context"].get("required", [])
            assert "knowledge_base" in schemas["list_sources"].get("required", [])
            await mcp.call_tool("search_context", {"query": "q"})
            assert facade.calls[-1][3] == ("a", "b"), "searched across the selection"
            await mcp.call_tool("search_context", {"query": "q", "knowledge_base": "b"})
            assert facade.calls[-1][3] is None, "a named knowledge base is an ordinary search"
        assert kb_scope.across() is None

    asyncio.run(run())


def test_a_selection_is_read_from_the_query():
    config = PheasantConfig()
    assert kb_endpoints.selection_from(b"kb=a,b&kb=b&kb=c", config) == ("a", "b", "c")
    assert kb_endpoints.selection_from(b"", config) == ()


def test_a_knowledge_base_url_serves_the_configured_knowledge_base_over_http(region):
    status, body = rpc(region, "/k/kb/mcp/", "tools/list")
    assert status == 200, body
    tools = {tool["name"]: tool for tool in body["result"]["tools"]}
    assert "knowledge_base" not in tools["register_source"]["inputSchema"].get("required", [])
    assert set(tools) == names(region, "/mcp/"), "the same tools, one knowledge base"


def test_the_workspace_url_refuses_a_call_that_names_no_knowledge_base(region):
    for path in ("/mcp/workspace", "/mcp/workspace/"):
        status, body = rpc(region, path, "tools/call", {"name": "list_sources", "arguments": {}})
        assert status == 200, body
        assert body["result"]["isError"] is True
        assert "acts on one knowledge base" in json.dumps(body)
    assert names(region, "/mcp/workspace/agent") == names(region, "/mcp/agent")


def test_mcp_info_lists_the_knowledge_base_urls(region):
    info = region.get("/mcp/info", headers={"Authorization": "Bearer admin-test-token"}).json()
    urls = info["knowledge_base_urls"]
    assert urls["knowledge_base"] == "kb"
    assert urls["this_knowledge_base"].endswith("/k/kb/mcp")
    assert urls["workspace"].endswith("/mcp/workspace")
    agent = urls["profiles"]["agent"]
    assert agent["this_knowledge_base"].endswith("/k/kb/mcp/agent")
    assert agent["workspace"].endswith("/mcp/workspace/agent")
    assert info["stdio_scopes"]["this_knowledge_base"] == ["--knowledge-base", "kb"]


# -- client config ------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["local", "docker-exec", "docker-run"])
def test_client_config_can_pin_a_profile(mode):
    plain = agent_mcp_config(mode)["mcpServers"]["pheasant"]["args"]
    pinned = agent_mcp_config(mode, profile="agent")["mcpServers"]["pheasant"]["args"]
    assert pinned == [*plain, "--profile", "agent"]
    assert "--profile" not in plain, "without --profile the config is what it always was"


def test_pheasant_mcp_passes_a_profile_only_when_asked(tmp_path, monkeypatch):
    from pheasant import cli

    config = tmp_path / "pheasant.yaml"
    config.write_text(
        f"pheasant:\n  name: kb\n  defaults: standalone\n  state_path: {tmp_path / 'state'}\n"
        f"  exports_path: {tmp_path / 'exports'}\n  workspace_root: {tmp_path}\nsources: []\n",
        encoding="utf-8",
    )
    calls: list[tuple] = []
    monkeypatch.setattr(
        "pheasant.mcp_server.server.run_mcp_server",
        lambda cfg, transport="stdio", **kwargs: calls.append((transport, kwargs)),
    )
    assert cli.main(["mcp", "--config", str(config), "--profile", "agent"]) == 0
    assert cli.main(["mcp", "--config", str(config)]) == 0
    assert calls == [("stdio", {"profile": "agent"}), ("stdio", {})]


def test_a_stdio_server_can_serve_a_knowledge_base_or_the_workspace(tmp_path, monkeypatch):
    from pheasant import cli
    from pheasant.mcp_server import kb_endpoints

    config = tmp_path / "pheasant.yaml"
    config.write_text(
        f"pheasant:\n  name: kb\n  defaults: standalone\n  state_path: {tmp_path / 'state'}\n"
        f"  exports_path: {tmp_path / 'exports'}\n  workspace_root: {tmp_path}\nsources: []\n",
        encoding="utf-8",
    )
    calls: list[dict] = []
    monkeypatch.setattr(
        "pheasant.mcp_server.server.run_mcp_server",
        lambda cfg, transport="stdio", **kwargs: calls.append(kwargs),
    )
    base = ["mcp", "--config", str(config)]
    assert cli.main([*base, "--knowledge-base", "team-a", "--profile", "agent"]) == 0
    assert cli.main([*base, "--workspace"]) == 0
    assert cli.main([*base, "--workspace", "a,b,a"]) == 0
    assert calls == [
        {"profile": "agent", "knowledge_bases": ("team-a",)},
        {"knowledge_bases": ()},
        {"knowledge_bases": ("a", "b")},
    ]
    with pytest.raises(SystemExit):
        cli.main([*base, "--knowledge-base", "a", "--workspace"])

    # What the pin means to every call the server then answers.
    with kb_endpoints.pinned(("team-a",)):
        assert kb_endpoints.current() == kb_endpoints.Endpoint("kb", ("team-a",))
    with kb_endpoints.pinned(()):
        assert kb_endpoints.current() == kb_endpoints.Endpoint("workspace", ())
    with kb_endpoints.pinned(None):
        assert kb_endpoints.current() is None

    # And the client config says it the same way.
    plain = agent_mcp_config("local")["mcpServers"]["pheasant"]["args"]
    one = agent_mcp_config("local", profile="agent", knowledge_base="team-a")
    assert one["mcpServers"]["pheasant"]["args"] == [
        *plain,
        *("--profile", "agent", "--knowledge-base", "team-a"),
    ]
    every = agent_mcp_config("local", workspace="")["mcpServers"]["pheasant"]["args"]
    assert every == [*plain, "--workspace"]
    some = agent_mcp_config("local", workspace="a,b")["mcpServers"]["pheasant"]["args"]
    assert some == [*plain, "--workspace", "a,b"]
