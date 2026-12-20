"""Web research's region switch over MCP: ``configure_web_research``.

A mixin plus a registration function, like ``model_tools.py``. The adapter
over `services.web_research`, the operation behind ``GET``/``PUT
/research/settings`` and ``@web on|off|status``. The per-answer switch is
``ask_knowledge_base``'s ``web`` argument.
"""

from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class WebResearchTools:
    """``services.web_research`` adapters. Parse, call, return."""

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
        """Read or set the region's web research (Admin to set). With no mode or
        keep, returns the settings and whether a search key is connected. mode:
        off, fallback (read the web only when the knowledge base cannot answer)
        or always. keep: register the pages an answer cited as sources.
        """
        return tools.configure_web_research(knowledge_base, mode, keep, principal)
