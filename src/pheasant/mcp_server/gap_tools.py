from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class GapTools:
    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def list_gaps(  # noqa: PLR0913 - one argument per filter
        self,
        knowledge_base: str,
        status: str | None = None,
        cause: str | None = None,
        sort: str = "demand",
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import gaps

        return gaps.list_gaps(
            self.services,
            gaps.GapQuery(
                status=status or None,
                cause=cause or None,
                sort=sort,
                limit=limit,
                offset=offset,
                knowledge_base=knowledge_base,
            ),
        )

    def describe_gap(self, knowledge_base: str, gap_id: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import gaps

        return gaps.describe_gap(self.services, gap_id, knowledge_base)

    def update_gap(  # noqa: PLR0913 - one argument per action field
        self,
        knowledge_base: str,
        gap_id: str,
        action: str,
        owner: str | None = None,
        reason: str | None = None,
        target: str | None = None,
        text: str | None = None,
        candidate_id: str | None = None,
        note: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import gaps

        return gaps.update_gap(
            self.services,
            gaps.GapAction(
                gap_id=gap_id,
                action=action,
                owner=owner,
                reason=reason,
                target=target,
                text=text,
                candidate_id=candidate_id,
                note=note,
                knowledge_base=knowledge_base,
                transport="mcp",
            ),
        )

    def recheck_gap(self, knowledge_base: str, gap_id: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import gaps

        return gaps.recheck_gap(self.services, gap_id, knowledge_base)

    def mark_unanswered(
        self,
        knowledge_base: str,
        question: str | None = None,
        interaction_id: str | None = None,
        reason: str | None = None,
        session_id: str | None = None,
        undo: bool = False,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import gaps, unanswered

        if undo:
            return unanswered.undo(self.services, None, interaction_id, knowledge_base)
        return gaps.mark_unanswered(
            self.services,
            gaps.UnansweredMark(
                question=question,
                interaction_id=interaction_id,
                reason=reason,
                session_id=session_id,
                modality="mcp",
                knowledge_base=knowledge_base,
            ),
        )


def register_gap_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["list_gaps"])
    @anticipated
    def list_gaps(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        status: str | None = None,
        cause: str | None = None,
        sort: str = "demand",
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        return tools.list_gaps(knowledge_base, status, cause, sort, limit, offset)

    @mcp.tool(description=TOOLS["describe_gap"])
    @anticipated
    def describe_gap(knowledge_base: str, gap_id: str) -> dict:
        return tools.describe_gap(knowledge_base, gap_id)

    @mcp.tool(description=TOOLS["update_gap"])
    @anticipated
    def update_gap(  # noqa: PLR0913 - one argument per action field
        knowledge_base: str,
        gap_id: str,
        action: str,
        owner: str | None = None,
        reason: str | None = None,
        target: str | None = None,
        text: str | None = None,
        candidate_id: str | None = None,
        note: str | None = None,
    ) -> dict:
        return tools.update_gap(
            knowledge_base, gap_id, action, owner, reason, target, text, candidate_id, note
        )

    @mcp.tool(description=TOOLS["recheck_gap"])
    @anticipated
    def recheck_gap(knowledge_base: str, gap_id: str) -> dict:
        return tools.recheck_gap(knowledge_base, gap_id)

    @mcp.tool(description=TOOLS["mark_unanswered"])
    @anticipated
    def mark_unanswered(
        knowledge_base: str,
        question: str | None = None,
        interaction_id: str | None = None,
        reason: str | None = None,
        session_id: str | None = None,
        undo: bool = False,
    ) -> dict:
        return tools.mark_unanswered(
            knowledge_base, question, interaction_id, reason, session_id, undo
        )
