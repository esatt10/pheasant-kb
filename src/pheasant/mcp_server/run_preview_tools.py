from pheasant.mcp_server.descriptions import TOOLS
from pheasant.services import run_preview


def register_run_preview_tools(mcp, tools, anticipated):
    @mcp.tool(description=TOOLS["preview_sync_run"])
    @anticipated
    def preview_sync_run(
        knowledge_base: str,
        source_name: str = "",
        mode: str = "incremental",
        targets: list[str] | None = None,
        connection: str | None = None,
    ) -> dict:
        return run_preview.preview(
            tools.services,
            run_preview.SyncPreviewRequest(
                source_name,
                knowledge_base,
                mode,
                tuple(targets or ()),
                connection,
                bool(tools.services.config.security.allow_agent_private_urls),
            ),
        )

    @mcp.tool(description=TOOLS["run_previewed_sync"])
    @anticipated
    def run_previewed_sync(
        knowledge_base: str, source_name: str, preview_token: str, mode: str = "incremental"
    ) -> dict:
        request = run_preview.SyncPreviewRequest(source_name, knowledge_base, mode)
        return run_preview.run(tools.services, request, preview_token, tools.start_sync_source)
