from pheasant.mcp_server import kb_endpoints
from pheasant.mcp_server.descriptions import TOOLS
from pheasant.services import builder_concepts, fluid, fluid_search, kb_scope


def register_fluid_search_tools(mcp, tools, anticipated):
    @mcp.tool(description=TOOLS["search_builder_concepts"])
    @anticipated
    def search_builder_concepts(
        query: str,
        depth: str,
        knowledge_bases: list[str],
        files: list[dict[str, str]],
        limit: int = 10,
    ):
        endpoint = kb_endpoints.current()
        if endpoint is None or endpoint.kind != "workspace":
            raise ValueError("builder search requires the workspace MCP endpoint")
        with kb_scope.searching_across(endpoint.knowledge_bases):
            service, actor = fluid.builder_context(tools.services)
            return builder_concepts.search(
                service, actor, query, depth, knowledge_bases, files, limit
            )

    @mcp.tool(description=TOOLS["search_composition"])
    @anticipated
    def search_composition(
        composition_v1: bool,
        composition_id: str | None = None,
        query: str = "",
        limit: int = 10,
        idempotency_key: str | None = None,
        expression: dict | None = None,
        target: dict | None = None,
    ):
        if composition_v1 is not True:
            raise ValueError("composition_v1 must be true")
        endpoint = kb_endpoints.current()
        if endpoint is None or endpoint.kind != "workspace":
            raise ValueError("composition tools require the workspace MCP endpoint")
        origins = set(endpoint.knowledge_bases)
        with kb_scope.searching_across(endpoint.knowledge_bases):
            service, actor = fluid.builder_context(tools.services)
            return fluid_search.search(
                service,
                actor,
                composition_id,
                query,
                limit,
                origins=origins,
                expression=expression,
                target=target,
                idempotency_key=idempotency_key,
            )
