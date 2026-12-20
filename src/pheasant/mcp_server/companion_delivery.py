"""Builder package discovery on the workspace transport."""

from pheasant.mcp_server import kb_endpoints
from pheasant.mcp_server.descriptions import TOOLS
from pheasant.services import companion_packages, fluid, kb_scope


def register_delivery(mcp, tools, anticipated):
    @mcp.tool(description=TOOLS["find_question_packages"])
    @anticipated
    def find_question_packages(composition_id: str, query: str, limit: int = 10):
        """Find source passages in a saved composition, keeping question routes separate."""
        endpoint = kb_endpoints.current()
        if endpoint is None or endpoint.kind != "workspace":
            raise ValueError("workspace endpoint required")
        with kb_scope.searching_across(endpoint.knowledge_bases):
            service, actor = fluid.builder_context(tools.services)
            return companion_packages.search(
                service, actor, composition_id, query, limit, origins=set(endpoint.knowledge_bases)
            )
