"""Opt-in extractive composition Ask for workspace MCP endpoints."""

from pheasant.mcp_server import kb_endpoints
from pheasant.services import fluid, fluid_ask, kb_scope


def register_fluid_ask_tools(mcp, tools, anticipated):
    @mcp.tool()
    @anticipated
    def ask_composition(
        composition_v1: bool,
        composition_id: str,
        question: str,
        limit: int = 3,
        idempotency_key: str | None = None,
    ):
        """Return indexed excerpts from an authorized private composition."""
        if composition_v1 is not True:
            raise ValueError("composition_v1 must be true")
        endpoint = kb_endpoints.current()
        if endpoint is None or endpoint.kind != "workspace":
            raise ValueError("composition tools require the workspace MCP endpoint")
        with kb_scope.searching_across(endpoint.knowledge_bases):
            service, actor = fluid.builder_context(tools.services)
            return fluid_ask.ask(
                service,
                actor,
                composition_id,
                question,
                limit,
                origins=set(endpoint.knowledge_bases),
                idempotency_key=idempotency_key,
            )
