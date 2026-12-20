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
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import web_research
        from pheasant.services.artifacts import owner

        changes = {k: v for k, v in (("mode", mode), ("keep", keep)) if v is not None}
        if not changes:
            return web_research.describe(self.services, knowledge_base)
        return web_research.update(self.services, changes, owner(principal), knowledge_base)


def register_web_research_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["configure_web_research"])
    @anticipated
    def configure_web_research(
        knowledge_base: str,
        mode: str | None = None,
        keep: bool | None = None,
        principal: str | None = None,
    ) -> dict:
        return tools.configure_web_research(knowledge_base, mode, keep, principal)
