from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class InventoryTools:
    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def _require_readable(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def describe_knowledge_base(
        self,
        knowledge_base: str,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_readable(knowledge_base)
        from pheasant.services import inventory

        return inventory.overview(self.services, knowledge_base, principal, principal_groups)

    def list_documents(  # noqa: PLR0913 - one argument per filter
        self,
        knowledge_base: str,
        source_name: str | None = None,
        extensions: list[str] | None = None,
        path_contains: str | None = None,
        order: str = "path",
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        path_prefix: str | None = None,
        exclude_documents: list[str] | None = None,
        as_of: str | None = None,
    ) -> dict:
        self._require_readable(knowledge_base)
        from pheasant.services import inventory

        return inventory.documents(
            self.services,
            inventory.DocumentsRequest(
                knowledge_base=knowledge_base,
                source_name=source_name,
                extensions=list(extensions or []),
                path_contains=path_contains,
                order=order,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
                path_prefix=path_prefix,
                exclude_documents=list(exclude_documents or []),
                as_of=as_of,
            ),
        )

    def describe_source(
        self,
        knowledge_base: str,
        source_name: str,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_readable(knowledge_base)
        from pheasant.services import inventory_detail

        return inventory_detail.source(
            self.services, source_name, knowledge_base, principal, principal_groups
        )

    def describe_document(
        self,
        knowledge_base: str,
        path: str,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_readable(knowledge_base)
        from pheasant.services import inventory_detail

        return inventory_detail.document(
            self.services, path, source_name, knowledge_base, principal, principal_groups
        )

    def get_entity(
        self,
        knowledge_base: str,
        entity_id: str | None = None,
        name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import entities

        return entities.card(
            self.services,
            entity_id=entity_id,
            name=name,
            knowledge_base=knowledge_base,
            principal=principal,
            principal_groups=principal_groups,
        )

    def list_quality_issues(  # noqa: PLR0913 - one argument per filter
        self,
        knowledge_base: str,
        source_name: str | None = None,
        severity: str | None = None,
        code: str | None = None,
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import quality

        return quality.quality_issues(
            self.services,
            quality.QualityRequest(
                knowledge_base=knowledge_base,
                source_name=source_name,
                severity=severity,
                code=code,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )

    def list_document_links(  # noqa: PLR0913 - one argument per filter
        self,
        knowledge_base: str,
        source_name: str | None = None,
        other_source: str | None = None,
        edge_types: list[str] | None = None,
        cross_source_only: bool = False,
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        document: str | None = None,
        direction: str | None = None,
    ) -> dict:
        self._require_readable(knowledge_base)
        from pheasant.services import inventory_detail

        return inventory_detail.links(
            self.services,
            inventory_detail.LinksRequest(
                knowledge_base=knowledge_base,
                source_name=source_name,
                other_source=other_source,
                edge_types=list(edge_types or []),
                cross_source_only=cross_source_only,
                document=document,
                direction=direction,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )

    def browse_source(  # noqa: PLR0913 - one argument per filter
        self,
        knowledge_base: str,
        source_name: str | None = None,
        path: str = "",
        limit: int = 200,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_readable(knowledge_base)
        from pheasant.services import source_browser

        return source_browser.browse(
            self.services,
            source_browser.BrowseRequest(
                knowledge_base=knowledge_base,
                source_name=source_name,
                path=path,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )

    def read_document(  # noqa: PLR0913 - one argument per filter
        self,
        knowledge_base: str,
        path: str,
        source_name: str | None = None,
        chunk_id: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        as_of: str | None = None,
        page: int | None = None,
        start: float | None = None,
        end: float | None = None,
    ) -> dict:
        self._require_readable(knowledge_base)
        from pheasant.services import source_browser

        return source_browser.read_document(
            self.services,
            source_browser.ReadRequest(
                path=path,
                knowledge_base=knowledge_base,
                source_name=source_name,
                chunk_id=chunk_id,
                principal=principal,
                principal_groups=principal_groups,
                as_of=as_of,
                page=page,
                start=start,
                end=end,
            ),
        )

    def export_source(  # noqa: PLR0913 - one argument per option
        self,
        knowledge_base: str,
        source_name: str,
        format: str = "zip",  # noqa: A002 - the tool's public argument name
        offset: int = 0,
        include_chunks: bool = False,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        path_prefix: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import source_export

        return source_export.export_source(
            self.services,
            source_export.ExportRequest(
                source_name=source_name,
                knowledge_base=knowledge_base,
                format=format,
                offset=offset,
                include_chunks=include_chunks,
                principal=principal,
                principal_groups=principal_groups,
                path_prefix=path_prefix,
            ),
        )


def register_inventory_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["describe_knowledge_base"])
    @anticipated
    def describe_knowledge_base(
        knowledge_base: str,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        return tools.describe_knowledge_base(knowledge_base, principal, principal_groups)

    @mcp.tool(description=TOOLS["list_documents"])
    @anticipated
    def list_documents(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        source_name: str | None = None,
        extensions: list[str] | None = None,
        path_contains: str | None = None,
        order: str = "path",
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        path_prefix: str | None = None,
        exclude_documents: list[str] | None = None,
        as_of: str | None = None,
    ) -> dict:
        return tools.list_documents(
            knowledge_base,
            source_name,
            extensions,
            path_contains,
            order,
            limit,
            offset,
            principal,
            principal_groups,
            path_prefix,
            exclude_documents,
            as_of,
        )

    @mcp.tool(description=TOOLS["describe_source"])
    @anticipated
    def describe_source(
        knowledge_base: str,
        source_name: str,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        return tools.describe_source(knowledge_base, source_name, principal, principal_groups)

    @mcp.tool(description=TOOLS["describe_document"])
    @anticipated
    def describe_document(
        knowledge_base: str,
        path: str,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        return tools.describe_document(
            knowledge_base, path, source_name, principal, principal_groups
        )

    @mcp.tool(description=TOOLS["get_entity"])
    @anticipated
    def get_entity(
        knowledge_base: str,
        entity_id: str | None = None,
        name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        return tools.get_entity(knowledge_base, entity_id, name, principal, principal_groups)

    @mcp.tool(description=TOOLS["list_quality_issues"])
    @anticipated
    def list_quality_issues(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        source_name: str | None = None,
        severity: str | None = None,
        code: str | None = None,
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        return tools.list_quality_issues(
            knowledge_base,
            source_name,
            severity,
            code,
            limit,
            offset,
            principal,
            principal_groups,
        )

    @mcp.tool(description=TOOLS["list_document_links"])
    @anticipated
    def list_document_links(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        source_name: str | None = None,
        other_source: str | None = None,
        edge_types: list[str] | None = None,
        cross_source_only: bool = False,
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        document: str | None = None,
        direction: str | None = None,
    ) -> dict:
        return tools.list_document_links(
            knowledge_base,
            source_name,
            other_source,
            edge_types,
            cross_source_only,
            limit,
            offset,
            principal,
            principal_groups,
            document,
            direction,
        )

    @mcp.tool(description=TOOLS["browse_source"])
    @anticipated
    def browse_source(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        source_name: str | None = None,
        path: str = "",
        limit: int = 200,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        return tools.browse_source(
            knowledge_base, source_name, path, limit, offset, principal, principal_groups
        )

    @mcp.tool(description=TOOLS["read_document"])
    @anticipated
    def read_document(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        path: str,
        source_name: str | None = None,
        chunk_id: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        as_of: str | None = None,
        page: int | None = None,
        start: float | None = None,
        end: float | None = None,
    ) -> dict:
        return tools.read_document(
            knowledge_base,
            path,
            source_name,
            chunk_id,
            principal,
            principal_groups,
            as_of,
            page,
            start,
            end,
        )

    @mcp.tool(description=TOOLS["export_source"])
    @anticipated
    def export_source(  # noqa: PLR0913 - one argument per option
        knowledge_base: str,
        source_name: str,
        format: str = "zip",  # noqa: A002 - the tool's public argument name
        offset: int = 0,
        include_chunks: bool = False,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        path_prefix: str | None = None,
    ) -> dict:
        return tools.export_source(
            knowledge_base,
            source_name,
            format,
            offset,
            include_chunks,
            principal,
            principal_groups,
            path_prefix=path_prefix,
        )
