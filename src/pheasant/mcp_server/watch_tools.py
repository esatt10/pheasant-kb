from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class WatchTools:
    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def watch_question(  # noqa: PLR0913 - one argument per field
        self,
        knowledge_base: str,
        question: str | None = None,
        artifact_id: str | None = None,
        sources: list[str] | None = None,
        title: str | None = None,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import watches

        return watches.watch(
            self.services,
            watches.WatchRequest(
                question=question,
                artifact_id=artifact_id,
                principal=principal,
                sources=list(sources or []),
                title=title,
                channel="mcp",
            ),
        )

    def list_watches(
        self,
        knowledge_base: str,
        state: str | None = None,
        limit: int = 200,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import watches

        return watches.list_watches(self.services, principal, state=state, limit=limit)

    def update_watch(
        self,
        knowledge_base: str,
        watch_id: str,
        state: str | None = None,
        seen: bool = False,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import watches

        return watches.update_watch(
            self.services, watch_id, principal, watches.WatchUpdate(state=state, seen=seen)
        )

    def unwatch(self, knowledge_base: str, watch_id: str, principal: str | None = None) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import watches

        return watches.unwatch(self.services, watch_id, principal)

    def list_watch_changes(
        self,
        knowledge_base: str,
        watch_id: str,
        limit: int = 20,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import watches

        return watches.list_changes(self.services, watch_id, principal, limit=limit)

    def list_watch_notices(
        self,
        knowledge_base: str,
        unread_only: bool = False,
        limit: int = 50,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import watch_notices

        return watch_notices.list_notices(
            self.services, principal, unread_only=unread_only, limit=limit
        )

    def mark_watch_notices_read(
        self,
        knowledge_base: str,
        ids: list[str] | None = None,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import watch_notices

        return watch_notices.mark_notices_read(self.services, principal, ids)


def register_watch_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["watch_question"])
    @anticipated
    def watch_question(  # noqa: PLR0913 - one argument per field
        knowledge_base: str,
        question: str | None = None,
        artifact_id: str | None = None,
        sources: list[str] | None = None,
        title: str | None = None,
        principal: str | None = None,
    ) -> dict:
        return tools.watch_question(
            knowledge_base, question, artifact_id, sources, title, principal
        )

    @mcp.tool(description=TOOLS["list_watches"])
    @anticipated
    def list_watches(
        knowledge_base: str,
        state: str | None = None,
        limit: int = 200,
        principal: str | None = None,
    ) -> dict:
        return tools.list_watches(knowledge_base, state, limit, principal)

    @mcp.tool(description=TOOLS["update_watch"])
    @anticipated
    def update_watch(
        knowledge_base: str,
        watch_id: str,
        state: str | None = None,
        seen: bool = False,
        principal: str | None = None,
    ) -> dict:
        return tools.update_watch(knowledge_base, watch_id, state, seen, principal)

    @mcp.tool(description=TOOLS["unwatch"])
    @anticipated
    def unwatch(knowledge_base: str, watch_id: str, principal: str | None = None) -> dict:
        return tools.unwatch(knowledge_base, watch_id, principal)

    @mcp.tool(description=TOOLS["list_watch_changes"])
    @anticipated
    def list_watch_changes(
        knowledge_base: str,
        watch_id: str,
        limit: int = 20,
        principal: str | None = None,
    ) -> dict:
        return tools.list_watch_changes(knowledge_base, watch_id, limit, principal)

    @mcp.tool(description=TOOLS["list_watch_notices"])
    @anticipated
    def list_watch_notices(
        knowledge_base: str,
        unread_only: bool = False,
        limit: int = 50,
        principal: str | None = None,
    ) -> dict:
        return tools.list_watch_notices(knowledge_base, unread_only, limit, principal)

    @mcp.tool(description=TOOLS["mark_watch_notices_read"])
    @anticipated
    def mark_watch_notices_read(
        knowledge_base: str, ids: list[str] | None = None, principal: str | None = None
    ) -> dict:
        return tools.mark_watch_notices_read(knowledge_base, ids, principal)
