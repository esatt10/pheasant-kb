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
