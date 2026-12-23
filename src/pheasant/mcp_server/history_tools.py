from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class HistoryTools:
    services: Any

    def list_document_versions(
        self,
        knowledge_base: str,
        path: str,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_readable(knowledge_base)
        from pheasant.services import history

        return history.document_versions(
            self.services,
            history.VersionsRequest(
                path=path,
                knowledge_base=knowledge_base,
                source_name=source_name,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )

    def add_past_pages(  # noqa: PLR0913 - one argument per option
        self,
        knowledge_base: str,
        source_name: str,
        as_of: str,
        documents: list[str] | None = None,
        dry_run: bool = False,
    ) -> dict:
        self._require_readable(knowledge_base)
        from pheasant.services import web_history

        return web_history.add_past_pages(
            self.services,
            web_history.PastPagesRequest(
                source_name=source_name,
                as_of=as_of,
                documents=documents,
                knowledge_base=knowledge_base,
                dry_run=dry_run,
            ),
        )


def register_history_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["list_document_versions"])
    @anticipated
    def list_document_versions(
        knowledge_base: str,
        path: str,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        return tools.list_document_versions(
            knowledge_base, path, source_name, principal, principal_groups
        )

    @mcp.tool(description=TOOLS["add_past_pages"])
    @anticipated
    def add_past_pages(
        knowledge_base: str,
        source_name: str,
        as_of: str,
        documents: list[str] | None = None,
        dry_run: bool = False,
    ) -> dict:
        return tools.add_past_pages(knowledge_base, source_name, as_of, documents, dry_run)
