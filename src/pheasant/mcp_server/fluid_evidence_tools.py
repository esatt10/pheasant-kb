"""Private current-cut evidence reads for workspace MCP."""

from pheasant.mcp_server import kb_endpoints
from pheasant.mcp_server.descriptions import TOOLS
from pheasant.services import fluid, fluid_evidence, kb_scope


def register_fluid_evidence_tools(mcp, tools, anticipated):
    def endpoint():
        current = kb_endpoints.current()
        if current is None or current.kind != "workspace":
            raise ValueError("composition tools require the workspace MCP endpoint")
        return current

    @mcp.tool(description=TOOLS["get_composition_evidence"])
    @anticipated
    def get_composition_evidence(composition_v1: bool, run_id: str):
        """Read your own receipt only while its evidence remains authorized."""
        if composition_v1 is not True:
            raise ValueError("composition_v1 must be true")
        with kb_scope.searching_across(endpoint().knowledge_bases):
            service, actor = fluid.builder_context(tools.services)
            return fluid_evidence.get(service, actor, run_id)

    @mcp.tool(description=TOOLS["find_composition_evidence"])
    @anticipated
    def find_composition_evidence(composition_v1: bool, origin: str, document_id: str):
        """Find your authorized receipts referring to an indexed document."""
        if composition_v1 is not True:
            raise ValueError("composition_v1 must be true")
        with kb_scope.searching_across(endpoint().knowledge_bases):
            service, actor = fluid.builder_context(tools.services)
            return fluid_evidence.reverse(service, actor, origin, document_id)
