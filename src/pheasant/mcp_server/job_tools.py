from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class JobTools:
    services: Any
    jobs: Any

    def start_source_export(  # noqa: PLR0913 - one argument per option
        self,
        knowledge_base: str,
        source_name: str,
        format: str = "zip",  # noqa: A002 - the tool's public argument name
        path_prefix: str | None = None,
        include_chunks: bool = False,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        from pheasant.services import export_jobs, source_export

        return export_jobs.start_export(
            self.services,
            self.jobs,
            source_export.ExportRequest(
                source_name=source_name,
                knowledge_base=knowledge_base,
                format=format,
                include_chunks=include_chunks,
                principal=principal,
                principal_groups=principal_groups,
                path_prefix=path_prefix,
            ),
        )

    def wait_for_job(self, job_id: str, timeout_seconds: float = 30.0) -> dict:
        from pheasant.services import job_wait

        return job_wait.wait_for_job(self.jobs, job_id, timeout_seconds)

    def list_activity(
        self,
        knowledge_base: str,
        limit: int = 50,
        active_only: bool = False,
        request_id: str | None = None,
    ) -> dict:
        from pheasant.services import activity

        return activity.list_activity(
            self.services,
            self.jobs,
            knowledge_base,
            limit=limit,
            active_only=active_only,
            request_id=request_id,
        )


def register_job_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["start_source_export"])
    @anticipated
    def start_source_export(  # noqa: PLR0913 - one argument per option
        knowledge_base: str,
        source_name: str,
        format: str = "zip",  # noqa: A002 - the tool's public argument name
        path_prefix: str | None = None,
        include_chunks: bool = False,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        return tools.start_source_export(
            knowledge_base,
            source_name,
            format,
            path_prefix,
            include_chunks,
            principal,
            principal_groups,
        )

    @mcp.tool(description=TOOLS["wait_for_job"])
    @anticipated
    def wait_for_job(job_id: str, timeout_seconds: float = 30.0) -> dict:
        return tools.wait_for_job(job_id, timeout_seconds)

    @mcp.tool(description=TOOLS["list_activity"])
    @anticipated
    def list_activity(
        knowledge_base: str,
        limit: int = 50,
        active_only: bool = False,
        request_id: str | None = None,
    ) -> dict:
        return tools.list_activity(knowledge_base, limit, active_only, request_id)
