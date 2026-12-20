"""MCP adapters for source sync preview and run."""

from pheasant.mcp_server.descriptions import TOOLS
from pheasant.services import run_preview


def register_run_preview_tools(mcp, tools, anticipated):
    @mcp.tool(description=TOOLS["preview_sync_run"])
    @anticipated
    def preview_sync_run(knowledge_base: str, source_name: str, mode: str = "incremental") -> dict:
        """Preview one source sync without starting it."""
        return run_preview.preview(
            tools.services, run_preview.SyncPreviewRequest(source_name, knowledge_base, mode)
        )

    @mcp.tool(description=TOOLS["run_previewed_sync"])
    @anticipated
    def run_previewed_sync(
        knowledge_base: str, source_name: str, preview_token: str, mode: str = "incremental"
    ) -> dict:
        """Start a previewed sync; follow list_activity and stop with cancel_sync."""
        request = run_preview.SyncPreviewRequest(source_name, knowledge_base, mode)
        return run_preview.run(tools.services, request, preview_token, tools.start_sync_source)
