from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import PROMPTS, TOOLS


def register_graph_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["get_graph_neighbors"])
    @anticipated
    def get_graph_neighbors(  # noqa: PLR0913 - additive walk bounds
        knowledge_base: str,
        node_id: str,
        depth: int = 2,
        edge_types: list[str] | None = None,
        max_nodes: int | None = None,
        exclude_edge_types: list[str] | None = None,
        exclude_node_types: list[str] | None = None,
    ) -> dict:
        return tools.get_graph_neighbors(
            knowledge_base,
            node_id,
            depth,
            edge_types,
            max_nodes=max_nodes,
            exclude_edge_types=exclude_edge_types,
            exclude_node_types=exclude_node_types,
        )

    @mcp.tool(description=TOOLS["get_graph_slice"])
    @anticipated
    def get_graph_slice(  # noqa: PLR0913 - mirrors GET /graph/slice
        knowledge_base: str,
        node_id: str,
        depth: int = 1,
        limit: int = 100,
        edge_types: list[str] | None = None,
        exclude_edge_types: list[str] | None = None,
        exclude_node_types: list[str] | None = None,
    ) -> dict:
        return tools.get_graph_slice(
            knowledge_base,
            node_id,
            depth,
            edge_types,
            limit,
            exclude_edge_types=exclude_edge_types,
            exclude_node_types=exclude_node_types,
        )

    @mcp.tool(description=TOOLS["get_file_summary"])
    @anticipated
    def get_file_summary(
        knowledge_base: str,
        path: str,
        source_name: str | None = None,
    ) -> dict:
        return tools.get_file_summary(knowledge_base, path, source_name)

    @mcp.tool(description=TOOLS["get_repo_map"])
    @anticipated
    def get_repo_map(knowledge_base: str, source_name: str, depth: int = 3) -> dict:
        return tools.get_repo_map(knowledge_base, source_name, depth)

    @mcp.tool(description=TOOLS["explain_node"])
    @anticipated
    def explain_node(knowledge_base: str, node_id: str) -> dict:
        return tools.explain_node(knowledge_base, node_id)

    @mcp.prompt(description=PROMPTS["use_pheasant_for_raw_retrieval"])
    def use_pheasant_for_raw_retrieval(query: str = "") -> str:
        suffix = f"\nQuery: {query}" if query else ""
        return (
            "Call describe_retrieval once to learn the modes, sources and node types here. "
            "Then call search_context (mode=hybrid) with expand=true, or search_context_batch "
            "for several facets; do not call ask_knowledge_base. Judge each hit yourself from "
            "its text, provenance and graph block. Follow promising neighbours with "
            "get_graph_neighbors or get_graph_slice, read whole files with get_file_summary, "
            "and pin repeated runs with snapshot_id so they see one corpus."
            f"{suffix}"
        )
