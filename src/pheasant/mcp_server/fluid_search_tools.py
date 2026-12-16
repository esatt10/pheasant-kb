"""Opt-in composition search for MCP workspace and pinned endpoints."""

from pheasant.mcp_server import kb_endpoints
from pheasant.services import fluid, fluid_search, kb_scope


def register_fluid_search_tools(mcp, tools, anticipated):
    @mcp.tool()
    @anticipated
    def search_composition(
        composition_v1: bool,
        composition_id: str,
        query: str,
        limit: int = 10,
        idempotency_key: str | None = None,
    ):
        """Search an authorized composition using indexed lexical retrieval."""
        if composition_v1 is not True:
            raise ValueError("composition_v1 must be true")
        endpoint = kb_endpoints.current()
        if endpoint is None or endpoint.kind != "workspace":
            raise ValueError("composition tools require the workspace MCP endpoint")
        origins = set(endpoint.knowledge_bases)
        with kb_scope.searching_across(endpoint.knowledge_bases):
            service, actor = fluid.from_context(tools.services)
            return fluid_search.search(
                service,
                actor,
                composition_id,
                query,
                limit,
                origins=origins,
                idempotency_key=idempotency_key,
            )
