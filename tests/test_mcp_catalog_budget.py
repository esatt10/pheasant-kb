"""What ``tools/list`` costs every client, held under a ceiling per owner.

Every client that connects is sent every tool definition it may call before
it asks anything, and a budget nothing checks is one that grows back. So the
definitions are measured here the way a client receives them -- the JSON of
each listed tool -- and held under a ceiling per *owner*: core, and each
installed extension on its own line, so an extension that grows fails its
own ceiling rather than eating core's. Lower a ceiling in the change that
earns it; raising one is a decision to say out loud in review.

The server is built with a stand-in tool facade: listing never calls a tool,
so no region is needed, and the numbers are those of the code alone.
"""

from __future__ import annotations

import asyncio
import json
from unittest import mock

import pytest

pytest.importorskip("mcp")

from pheasant import extensions  # noqa: E402
from pheasant.config.schema import PheasantConfig  # noqa: E402
from pheasant.mcp_server import profiles, server, skills  # noqa: E402
from pheasant.mcp_server.schema_titles import without_generated_titles  # noqa: E402

#: Bytes of `tools/list` JSON per owner, as an Admin (or stdio) is sent it.
#: Measured 2026-12-05: core 122,858, harness 20,942, gtm 19,293.
#: Raised core to 129,000 on 2026-12-12 for watched questions (#187): its seven
#: tools add 4,649 bytes, past the 2,095 left, and seven is what the design
#: merged in #182 asked for. Measured then: core 128,554.
#: Raised core to 132,000 on 2026-12-12 when knowledge gaps (#188) met watched
#: questions on main: the five gap tools (2,869 bytes) on top of 128,554.
#: Measured then: core 131,423.
#: Raised core to 133,000 on 2026-12-12 for many knowledge bases per region
#: (#190), on Evan's word in review: create/manage/list_knowledge_bases add
#: 1,293 bytes after trimming, on top of #188. Measured then: core 132,716.
#: Raised core to 134,000 on 2026-12-12 for web research: configure_web_research
#: (the region's switch, which Evan asked to reach from MCP) and ask_knowledge_base's
#: `web` argument add 950 bytes. Measured then: core 133,666.
#: Raised core to 136,000 on 2026-12-13 when live sources (#193) met web research on
#: main: one live_sources tool (1,333 bytes) and a live option on search_context,
#: search_context_batch and ask_knowledge_base, on top of 133,666, less 146
#: bytes trimmed from ask_knowledge_base's argument text. Measured then:
#: core 135,217.
#: Raised core to 140,000 on 2026-12-13 for Team ready: set_source_owner,
#: refresh_source_permissions, verify_answer, list_verifications and
#: list_audit_events, and manage_knowledge_base's member actions add ~3,900
#: bytes. Measured then: core 139,109.
#: Raised core to 141,000 on 2026-12-13 for evidence conflicts and answer reuse:
#: one conflicts tool (an action, like live_sources), configure_answer_reuse and
#: ask_knowledge_base's reuse argument, less what was trimmed from its text.
#: Measured then: core 140,756.
#: Raised core to 142,000 on 2026-12-13 for offboarding: one offboarding tool
#: (an action: list, disable, enable, sessions) adds 786 bytes. Measured then:
#: core 141,542.
#: Raised harness to 22,200 on 2026-12-13: harness_start_run takes source_names,
#: as POST /harness/runs does, so an agent on /mcp can start a run that reads
#: indexed sources (142 bytes on top of 21,967). Measured then: harness 22,109.
#: Raised core to 144,500 on 2026-12-13 for the sensitive content guard, which
#: Evan asked to reach from MCP: four tools (set_guard_policy, which reads when
#: given no changes, list_sensitive_findings, resolve_finding,
#: scan_for_sensitive_content; 2,486 bytes after folding a read tool and an
#: erase tool into them). Measured then: core 144,293.
#: core raised to 145,800 on 2026-12-14 for the `stewardship` tool (who added,
#: keeps and answers for documents; one tool with an action): measured 145,327.
#: core raised to 146,800 on 2026-12-14 for who can open each knowledge base,
#: which Evan asked to make easier to set and see: list_knowledge_bases'
#: `access` and manage_knowledge_base's access/set_access with owner,
#: add_members and remove_members (~870 bytes after trimming). Measured 146,199.
#: core raised to 147,400 on 2026-12-14 for write visibility (Phase 2 of the
#: unified proposal): wait_for_visible and search_context's `visible_after`,
#: the MCP twin of the UI's "Searchable now". Measured 147,109.
#: core raised to 148,100 on 2026-12-15 for the entity registry's get_entity,
#: the MCP twin of the UI's entity card. Measured 147,863.
#: core raised to 149,200 on 2026-12-15 for the ingest monitor's twins
#: (get_ingest_monitor, recheck_documents' `when`, configure_sync_pipeline's
#: `fetch`). Measured 148,922.
OWNER_CEILINGS = {"core": 149_200, "harness": 22_200, "gtm": 20_000}
#: Where an extension not named above starts.
NEW_EXTENSION_CEILING = 25_000
#: No one definition may cost more than this (ask_knowledge_base: 7,200).
TOOL_CEILING = 7_500
#: `/mcp/agent` with both extensions (53,275) and with none.
#: Raised to 58,500 on 2026-12-12 for the harness overhaul (#185): six harness
#: tools join the agent URL (attach files, wait, resume, approve, cancel,
#: outputs; 3,136 bytes) so an agent can follow and answer a run without the
#: operator URL. Measured then: 57,386, and 58,016 with #188's mark_unanswered.
#: Raised to 58,700 on 2026-12-12 for live sources' live option on the agent
#: URL's search and answer tools. Measured 2026-12-13 with web research too
#: (ask_knowledge_base's argument text trimmed to fit): 58,612. Raised to
#: 66,000 on 2026-12-13: the agent URL gained the per-knowledge-base tools an
#: agent works with (watches, saved artifacts, quality; 7,123 bytes).
#: Raised to 66,400 on 2026-12-14 for knowledge base access and
#: search_context's `web` (the core ceilings below): measured 66,183.
#: Raised to 67,100 on 2026-12-14: wait_for_visible joins the agent URL, since
#: an agent that writes then searches is who a write token is for. 66,785.
AGENT_CEILING = 67_100
#: Raised to 46,500 on 2026-12-12: ask_knowledge_base's `web` argument (180
#: bytes) is the per-answer web switch. Measured then: 46,160, and 46,378
#: with live sources' live option on 2026-12-13. Raised to 53,800 the same
#: day for the agent URL's watch, artifact and quality tools: measured 53,519.
#: Raised to 54,400 on 2026-12-14 for knowledge base access (above): 54,073.
#: Raised to 54,700 on 2026-12-14 for wait_for_visible (above): 54,409.
AGENT_CORE_CEILING = 54_700


class _Facade:
    def __getattr__(self, name):
        return mock.MagicMock()


def build(monkeypatch, *, extensions_installed: bool = True, **kwargs):
    monkeypatch.setattr(server, "create_mcp_tools", lambda config, vector=None: _Facade())
    if not extensions_installed:
        for module in (extensions, server, profiles, skills):
            monkeypatch.setattr(module, "installed_extensions", lambda: ())
    return server.create_mcp_server(PheasantConfig(), **kwargs)


def listed(mcp, profile: str | None = None) -> list:
    async def run():
        with profiles.serving(profile):
            return await mcp.list_tools()

    return asyncio.run(run())


def size(tool) -> int:
    return len(json.dumps(tool.model_dump(mode="json", exclude_none=True, by_alias=True)))


def owners() -> dict[str, str]:
    return {
        name: extension.id
        for extension in extensions.installed_extensions()
        for name in extension.mcp_permissions
    }


def test_each_owner_stays_under_its_ceiling(monkeypatch):
    mcp = build(monkeypatch)
    owner_of = owners()
    spent: dict[str, int] = {}
    for tool in listed(mcp):
        owner = owner_of.get(tool.name, "core")
        spent[owner] = spent.get(owner, 0) + size(tool)
    for owner, total in spent.items():
        ceiling = OWNER_CEILINGS.get(owner, NEW_EXTENSION_CEILING)
        assert total <= ceiling, f"{owner}'s tools/list share is {total} bytes, over {ceiling}"


def test_no_single_definition_outgrows_the_tool_ceiling(monkeypatch):
    oversized = {
        tool.name: size(tool) for tool in listed(build(monkeypatch)) if size(tool) > TOOL_CEILING
    }
    assert not oversized, f"split these or move their guidance to a skill: {oversized}"


def test_no_listed_schema_carries_a_generated_title(monkeypatch):
    def titles(schema, path=""):
        if isinstance(schema, dict):
            for key, value in schema.items():
                if key == "title" and isinstance(value, str):
                    yield path
                elif key not in ("default", "const", "enum", "examples"):
                    yield from titles(value, f"{path}/{key}")
        elif isinstance(schema, list):
            for index, item in enumerate(schema):
                yield from titles(item, f"{path}/{index}")

    found = {tool.name: list(titles(tool.input_schema)) for tool in listed(build(monkeypatch))}
    assert not {name: paths for name, paths in found.items() if paths}


def test_dropping_titles_keeps_what_is_not_one():
    schema = {
        "title": "Request",
        "type": "object",
        "properties": {
            "title": {"title": "Title", "type": "string"},
            "body": {"title": "Body", "default": {"title": "kept, a value"}},
            "kind": {"enum": ["title"], "const": "title"},
        },
        "$defs": {"Inner": {"title": "Inner", "properties": {"n": {"title": "N"}}}},
    }
    assert without_generated_titles(schema) == {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "body": {"default": {"title": "kept, a value"}},
            "kind": {"enum": ["title"], "const": "title"},
        },
        "$defs": {"Inner": {"properties": {"n": {}}}},
    }


def test_registered_schemas_are_untouched(monkeypatch):
    """Only the listing loses titles: what arguments are checked against is as registered."""

    mcp = build(monkeypatch)
    registered = {tool.name: tool.parameters for tool in mcp._tool_manager.list_tools()}
    assert any("title" in json.dumps(schema) for schema in registered.values())


def test_the_agent_url_stays_under_its_ceiling(monkeypatch):
    total = sum(size(tool) for tool in listed(build(monkeypatch), profiles.AGENT))
    assert total <= AGENT_CEILING, total


def test_without_extensions_the_agent_url_is_the_core_list(monkeypatch):
    extension_tools = set(owners())
    mcp = build(monkeypatch, extensions_installed=False)
    tools = listed(mcp, profiles.AGENT)
    assert {tool.name for tool in tools} == set(profiles.AGENT_CORE_TOOLS)
    assert sum(size(tool) for tool in tools) <= AGENT_CORE_CEILING
    assert list(mcp.pheasant_profiles) == [profiles.AGENT], "no extension, no extension URL"
    assert not extension_tools & {tool.name for tool in listed(mcp)}


def test_descriptions_are_listed_dedented(monkeypatch):
    """A docstring keeps its indentation before Python 3.13; a listing must not.

    Without this the same server sent ~6% more on 3.11/3.12 (the image's
    interpreter) than on 3.13, and every ceiling above held on one only.
    """

    import inspect

    indented = {
        tool.name
        for tool in listed(build(monkeypatch))
        if tool.description and tool.description != inspect.cleandoc(tool.description)
    }
    assert not indented, sorted(indented)
