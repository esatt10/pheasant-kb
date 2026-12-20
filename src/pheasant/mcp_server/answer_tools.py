from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class AnswerTools:
    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def list_conflicts(
        self,
        knowledge_base: str,
        status: str = "open",
        source_name: str | None = None,
        path_prefix: str | None = None,
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import conflicts

        return conflicts.list_conflicts(
            self.services,
            knowledge_base=knowledge_base,
            source_name=source_name,
            path_prefix=path_prefix,
            status=status,
            limit=limit,
            offset=offset,
            principal=principal,
        )

    def resolve_conflict(
        self,
        knowledge_base: str,
        conflict_id: str,
        action: str,
        side: str | None = None,
        note: str | None = None,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import conflicts

        return conflicts.resolve(
            self.services,
            conflict_id,
            action=action,
            side=side,
            note=note,
            knowledge_base=knowledge_base,
            principal=principal,
        )

    def configure_answer_reuse(
        self,
        knowledge_base: str,
        mode: str | None = None,
        ttl_seconds: int | None = None,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import answer_reuse
        from pheasant.services.artifacts import owner

        changes = {k: v for k, v in (("mode", mode), ("ttl_seconds", ttl_seconds)) if v is not None}
        if not changes:
            return answer_reuse.describe(self.services, knowledge_base)
        return answer_reuse.update(self.services, changes, owner(principal), knowledge_base)


def register_answer_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["conflicts"])
    @anticipated
    def conflicts(
        knowledge_base: str,
        action: str = "list",
        conflict_id: str | None = None,
        side: str | None = None,
        note: str | None = None,
        status: str = "open",
        source_name: str | None = None,
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
    ) -> dict:
        if action == "list":
            return tools.list_conflicts(
                knowledge_base, status, source_name, None, limit, offset, principal
            )
        return tools.resolve_conflict(
            knowledge_base, conflict_id or "", action, side, note, principal
        )

    @mcp.tool(description=TOOLS["configure_answer_reuse"])
    @anticipated
    def configure_answer_reuse(
        knowledge_base: str,
        mode: str | None = None,
        ttl_seconds: int | None = None,
        principal: str | None = None,
    ) -> dict:
        return tools.configure_answer_reuse(knowledge_base, mode, ttl_seconds, principal)
