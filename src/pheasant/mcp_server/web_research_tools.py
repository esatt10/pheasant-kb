from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class WebResearchTools:
    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def configure_web_research(
        self,
        knowledge_base: str,
        mode: str | None = None,
        keep: bool | None = None,
        principal: str | None = None,
        providers: list[str] | None = None,
        exa_type: str | None = None,
        exa_passages: bool | None = None,
        exa_monthly_cap_dollars: float | None = None,
        exa_over_cap: str | None = None,
        scope: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import web_research
        from pheasant.services.artifacts import owner

        given = (
            ("mode", mode),
            ("keep", keep),
            ("providers", providers),
            ("exa_type", exa_type),
            ("exa_passages", exa_passages),
            ("exa_monthly_cap_dollars", exa_monthly_cap_dollars),
            ("exa_over_cap", exa_over_cap),
        )
        changes: dict[str, Any] = {k: v for k, v in given if v is not None}
        if not changes:
            return web_research.describe(self.services, knowledge_base)
        if scope is not None:
            changes["scope"] = scope
        return web_research.update(self.services, changes, owner(principal), knowledge_base)

    def configure_web_search(
        self,
        exa_connection: str | None = None,
        exa_workspace_monthly_cap_dollars: float | None = None,
        exa_features: list[str] | None = None,
        reset: list[str] | None = None,
        principal: str | None = None,
    ) -> dict:
        from pheasant.services import search_providers
        from pheasant.services.artifacts import owner

        given = (
            ("exa_connection", exa_connection),
            ("exa_workspace_monthly_cap_dollars", exa_workspace_monthly_cap_dollars),
            ("exa_features", exa_features),
        )
        changes: dict[str, Any] = {k: v for k, v in given if v is not None}
        for name in reset or []:
            changes[str(name)] = None
        if not changes:
            return search_providers.describe(self.services)
        return search_providers.update(self.services, changes, owner(principal))


def register_web_research_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["configure_web_research"])
    @anticipated
    def configure_web_research(
        knowledge_base: str,
        mode: str | None = None,
        keep: bool | None = None,
        principal: str | None = None,
        providers: list[str] | None = None,
        exa_type: str | None = None,
        exa_passages: bool | None = None,
        exa_monthly_cap_dollars: float | None = None,
        exa_over_cap: str | None = None,
        scope: str | None = None,
    ) -> dict:
        return tools.configure_web_research(
            knowledge_base,
            mode,
            keep,
            principal,
            providers,
            exa_type,
            exa_passages,
            exa_monthly_cap_dollars,
            exa_over_cap,
            scope,
        )

    @mcp.tool(description=TOOLS["configure_web_search"])
    @anticipated
    def configure_web_search(
        exa_connection: str | None = None,
        exa_workspace_monthly_cap_dollars: float | None = None,
        exa_features: list[str] | None = None,
        reset: list[str] | None = None,
        principal: str | None = None,
    ) -> dict:
        return tools.configure_web_search(
            exa_connection, exa_workspace_monthly_cap_dollars, exa_features, reset, principal
        )
