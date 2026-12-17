"""Workspace MCP adapters for retained private evidence history."""

from pheasant.mcp_server import kb_endpoints
from pheasant.services import fluid, fluid_evidence, kb_scope


def register_fluid_evidence_history_tools(mcp, tools, anticipated):
    def call(fn):
        endpoint = kb_endpoints.current()
        if endpoint is None or endpoint.kind != "workspace":
            raise ValueError("evidence history requires a workspace endpoint")
        with kb_scope.searching_across(endpoint.knowledge_bases):
            service, actor = fluid.builder_context(tools.services)
            return fn(service, actor)

    @mcp.tool()
    @anticipated
    def list_composition_history(limit: int = 25):
        """List retained runs still authorized for the current person."""
        return call(lambda service, actor: fluid_evidence.list_history(service, actor, limit))

    @mcp.tool()
    @anticipated
    def get_composition_history(run_id: str):
        """Read retained indexed passages, subject to current access."""
        return call(lambda service, actor: fluid_evidence.history(service, actor, run_id))

    @mcp.tool()
    @anticipated
    def replay_composition_history(run_id: str):
        """Reconstruct retained output without executing a historical search."""
        return call(lambda service, actor: fluid_evidence.replay(service, actor, run_id))

    @mcp.tool()
    @anticipated
    def compare_composition_history(left_run_id: str, right_run_id: str):
        """Compare two retained, currently authorized evidence runs."""
        return call(
            lambda service, actor: fluid_evidence.compare(service, actor, left_run_id, right_run_id)
        )
