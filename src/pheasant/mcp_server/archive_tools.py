from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class ArchiveTools:
    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def archive_documents(  # noqa: PLR0913 - one argument per field
        self,
        knowledge_base: str,
        documents: list[str] | None = None,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        folders: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import archive, asking_first

        request = archive.ArchiveRequest(
            documents=list(documents or []),
            folders=folders,
            knowledge_base=knowledge_base,
            source_name=source_name,
            principal=principal,
            principal_groups=principal_groups,
            actor=principal or "mcp",
        )
        asked = asking_first.documents(self.services, request)
        return asked or archive.archive_documents(self.services, request)

    def reinstate_documents(  # noqa: PLR0913 - one argument per field
        self,
        knowledge_base: str,
        documents: list[str] | None = None,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        folders: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import archive

        return archive.reinstate_documents(
            self.services,
            archive.ArchiveRequest(
                documents=list(documents or []),
                folders=folders,
                knowledge_base=knowledge_base,
                source_name=source_name,
                principal=principal,
                principal_groups=principal_groups,
                actor=principal or "mcp",
            ),
        )

    def list_archived_documents(  # noqa: PLR0913 - one argument per filter
        self,
        knowledge_base: str,
        source_name: str | None = None,
        path_prefix: str | None = None,
        limit: int = 200,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import archive

        return archive.archived_documents(
            self.services,
            archive.ArchivedRequest(
                knowledge_base=knowledge_base,
                source_name=source_name,
                path_prefix=path_prefix,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )


def register_archive_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["archive_documents"])
    @anticipated
    def archive_documents(  # noqa: PLR0913 - one argument per field
        knowledge_base: str,
        documents: list[str] | None = None,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        folders: list[str] | None = None,
    ) -> dict:
        return tools.archive_documents(
            knowledge_base, documents, source_name, principal, principal_groups, folders
        )

    @mcp.tool(description=TOOLS["reinstate_documents"])
    @anticipated
    def reinstate_documents(  # noqa: PLR0913 - one argument per field
        knowledge_base: str,
        documents: list[str] | None = None,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        folders: list[str] | None = None,
    ) -> dict:
        return tools.reinstate_documents(
            knowledge_base, documents, source_name, principal, principal_groups, folders
        )

    @mcp.tool(description=TOOLS["list_archived_documents"])
    @anticipated
    def list_archived_documents(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        source_name: str | None = None,
        path_prefix: str | None = None,
        limit: int = 200,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        return tools.list_archived_documents(
            knowledge_base,
            source_name,
            path_prefix,
            limit,
            offset,
            principal,
            principal_groups,
        )
