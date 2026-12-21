from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class ExaTools:
    services: Any

    def list_exa_calls(
        self,
        knowledge_base: str = "",
        feature: str = "",
        workspace: str = "",
        days: int = 30,
        limit: int = 100,
        before: str = "",
    ) -> dict:
        from pheasant.services import exa_usage

        return exa_usage.calls(
            self.services,
            knowledge_base=knowledge_base or None,
            workspace=workspace or None,
            feature=feature or None,
            days=days,
            limit=limit,
            before=before or None,
        )

    def get_exa_spend(self, days: int = 30) -> dict:
        from pheasant.services import exa_usage

        return exa_usage.spend(self.services, days=days)

    def preview_exa_webset(self, knowledge_base: str, webset_id: str, connection: str = "") -> dict:
        from pheasant.services import exa_websets

        return exa_websets.preview(
            self.services,
            webset_id,
            knowledge_base=knowledge_base or None,
            connection=connection or None,
        )

    def link_exa_webset(
        self,
        knowledge_base: str,
        name: str,
        webset_id: str,
        table_name: str = "",
        connection: str = "",
        description: str = "",
    ) -> dict:
        from pheasant.services import exa_websets

        return exa_websets.link(
            self.services,
            name=name,
            webset_id=webset_id,
            knowledge_base=knowledge_base or None,
            connection=connection or None,
            table_name=table_name or None,
            description=description or None,
        )


def register_exa_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["list_exa_calls"])
    @anticipated
    def list_exa_calls(
        knowledge_base: str = "",
        feature: str = "",
        workspace: str = "",
        days: int = 30,
        limit: int = 100,
        before: str = "",
    ) -> dict:
        return tools.list_exa_calls(knowledge_base, feature, workspace, days, limit, before)

    @mcp.tool(description=TOOLS["get_exa_spend"])
    @anticipated
    def get_exa_spend(days: int = 30) -> dict:
        return tools.get_exa_spend(days)

    @mcp.tool(description=TOOLS["preview_exa_webset"])
    @anticipated
    def preview_exa_webset(knowledge_base: str, webset_id: str, connection: str = "") -> dict:
        return tools.preview_exa_webset(knowledge_base, webset_id, connection)

    @mcp.tool(description=TOOLS["link_exa_webset"])
    @anticipated
    def link_exa_webset(
        knowledge_base: str,
        name: str,
        webset_id: str,
        table_name: str = "",
        connection: str = "",
        description: str = "",
    ) -> dict:
        return tools.link_exa_webset(
            knowledge_base, name, webset_id, table_name, connection, description
        )
