from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class SourceUrlTools:
    services: Any
    config: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def edit_source_urls(  # noqa: PLR0913 - one argument per field
        self,
        knowledge_base: str,
        source_name: str,
        add: list[str] | None = None,
        remove: list[str] | None = None,
        sync_now: bool = True,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import source_urls

        return source_urls.edit_urls(
            self.services,
            source_urls.UrlEditRequest(
                source_name=source_name,
                add=list(add or []),
                remove=list(remove or []),
                knowledge_base=knowledge_base,
                allow_private=bool(self.config.security.allow_agent_private_urls),
                sync=sync_now,
            ),
        )


def register_source_url_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["edit_source_urls"])
    @anticipated
    def edit_source_urls(
        knowledge_base: str,
        source_name: str,
        add: list[str] | None = None,
        remove: list[str] | None = None,
        sync_now: bool = True,
    ) -> dict:
        return tools.edit_source_urls(knowledge_base, source_name, add, remove, sync_now)
