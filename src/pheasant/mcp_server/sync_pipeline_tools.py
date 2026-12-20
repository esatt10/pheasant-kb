from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class SyncPipelineTools:
    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def list_sync_pipelines(self, knowledge_base: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import sync_pipelines

        return sync_pipelines.pipelines(self.services, knowledge_base)

    def describe_sync_pipeline(self, knowledge_base: str, source_name: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import sync_pipelines

        return sync_pipelines.pipeline(self.services, source_name, knowledge_base)

    def configure_sync_pipeline(
        self,
        knowledge_base: str,
        source_name: str,
        settings: dict[str, Any],
        sync_now: bool = False,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import sync_pipelines

        return sync_pipelines.configure(
            self.services,
            sync_pipelines.PipelineChange(
                source_name, knowledge_base, dict(settings or {}), sync=sync_now
            ),
        )

    def configure_sync_defaults(
        self, knowledge_base: str, default_source_interval_seconds: int | None
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import sync_pipelines

        return sync_pipelines.set_defaults(self.services, default_source_interval_seconds, "mcp")

    def delete_sync_pipeline(self, knowledge_base: str, source_name: str, what: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import sync_pipelines

        return sync_pipelines.delete(self.services, source_name, what, knowledge_base)

    def list_pipeline_documents(  # noqa: PLR0913 - one argument per filter
        self,
        knowledge_base: str,
        source_name: str,
        state: str = "all",
        path_contains: str | None = None,
        path: str | None = None,
        limit: int = 100,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import sync_ledger

        if path:
            return sync_ledger.document(
                self.services, source_name, path, knowledge_base, principal, principal_groups
            )
        return sync_ledger.documents(
            self.services,
            sync_ledger.DocumentsRequest(
                source_name=source_name,
                knowledge_base=knowledge_base,
                state=state,
                path_contains=path_contains,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )

    def recheck_documents(
        self, knowledge_base: str, source_name: str, paths: list[str], when: str = "now"
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import sync_ledger

        return sync_ledger.recheck(
            self.services, source_name, list(paths or []), knowledge_base, when
        )

    def get_ingest_monitor(self, knowledge_base: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import ingest_monitor

        return ingest_monitor.monitor(self.services, knowledge_base)


def register_sync_pipeline_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["list_sync_pipelines"])
    @anticipated
    def list_sync_pipelines(knowledge_base: str) -> dict:
        return tools.list_sync_pipelines(knowledge_base)

    @mcp.tool(description=TOOLS["describe_sync_pipeline"])
    @anticipated
    def describe_sync_pipeline(knowledge_base: str, source_name: str) -> dict:
        return tools.describe_sync_pipeline(knowledge_base, source_name)

    @mcp.tool(description=TOOLS["configure_sync_pipeline"])
    @anticipated
    def configure_sync_pipeline(
        knowledge_base: str,
        source_name: str,
        settings: dict[str, Any],
        sync_now: bool = False,
    ) -> dict:
        return tools.configure_sync_pipeline(knowledge_base, source_name, settings, sync_now)

    @mcp.tool(description=TOOLS["configure_sync_defaults"])
    @anticipated
    def configure_sync_defaults(
        knowledge_base: str, default_source_interval_seconds: int | None
    ) -> dict:
        return tools.configure_sync_defaults(knowledge_base, default_source_interval_seconds)

    @mcp.tool(description=TOOLS["delete_sync_pipeline"])
    @anticipated
    def delete_sync_pipeline(knowledge_base: str, source_name: str, what: str) -> dict:
        return tools.delete_sync_pipeline(knowledge_base, source_name, what)

    @mcp.tool(description=TOOLS["list_pipeline_documents"])
    @anticipated
    def list_pipeline_documents(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        source_name: str,
        state: str = "all",
        path_contains: str | None = None,
        path: str | None = None,
        limit: int = 100,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        return tools.list_pipeline_documents(
            knowledge_base,
            source_name,
            state,
            path_contains,
            path,
            limit,
            offset,
            principal,
            principal_groups,
        )

    @mcp.tool(description=TOOLS["recheck_documents"])
    @anticipated
    def recheck_documents(
        knowledge_base: str, source_name: str, paths: list[str], when: str = "now"
    ) -> dict:
        return tools.recheck_documents(knowledge_base, source_name, paths, when)

    @mcp.tool(description=TOOLS["get_ingest_monitor"])
    @anticipated
    def get_ingest_monitor(knowledge_base: str) -> dict:
        return tools.get_ingest_monitor(knowledge_base)
