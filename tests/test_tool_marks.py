from __future__ import annotations

import pytest

pytest.importorskip("mcp")

from pheasant.mcp_server import tool_marks  # noqa: E402
from tests.test_mcp_catalog_budget import build, listed  # noqa: E402


def test_every_tool_says_if_it_only_reads(monkeypatch):
    monkeypatch.setenv("PHEASANT_FLUID_PILOT", "1")
    monkeypatch.setenv("PHEASANT_TABLES_PILOT", "1")
    tools = {tool.name: tool for tool in listed(build(monkeypatch))}
    assert all(tool.annotations.read_only_hint is not None for tool in tools.values())
    assert tools["search_context"].annotations.read_only_hint is True
    for name in ("ask_knowledge_base", "record_artifact", "remove_source", "live_sources"):
        assert tools[name].annotations.read_only_hint is False


def test_a_tool_has_exactly_one_mark():
    groups = (tool_marks.READS, tool_marks.CHANGES, tool_marks.REMOVES)
    assert len(frozenset().union(*groups)) == sum(len(group) for group in groups)


def test_a_new_tool_without_a_mark_stops_the_server():
    with pytest.raises(RuntimeError, match="brand_new_tool"):
        tool_marks.marks(["search_context", "brand_new_tool"])
