"""The knowledge gaps queue, over MCP.

A mixin plus a registration function, like ``inventory_tools.py``. Five
adapters over `services.gaps`, the same functions ``/gaps`` calls:

* ``list_gaps`` / ``describe_gap`` — the questions the region could not
  answer, grouped, with demand, cause and history;
* ``update_gap`` — assign, add a source, write a record, accept an alias,
  mark a fix applied, reject or reopen;
* ``recheck_gap`` — ask a gap's question again now;
* ``mark_unanswered`` — say an answer did not answer its question, which is
  how an agent feeds the queue.
"""

from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class GapTools:
    """``services.gaps`` adapters. Parse, call, return."""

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
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import gaps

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
    """Register the gap tools. ``mcp`` and ``anticipated`` are handed in so this
    module imports no SDK, for the reason ``register_readiness_tools`` gives."""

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
        """List questions this knowledge base could not answer, one gap per
        question however it was worded, with demand, cause, status and owner.
        status filters (default: open, assigned, fix_applied); sort is demand,
        recent or oldest. enabled is false, with a reason, when it is off."""

        return tools.list_gaps(knowledge_base, status, cause, sort, limit, offset)

    @mcp.tool(description=TOOLS["describe_gap"])
    @anticipated
    def describe_gap(knowledge_base: str, gap_id: str) -> dict:
        """One gap: demand, cause and evidence, its questions, history, actions."""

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
        """Work a gap. action: assign (owner), add_source (target), write_record
        (text), accept_alias (candidate_id), fix_applied (note), reject (reason)
        or reopen. No action closes a gap; a re-ask that finds a new document
        does."""

        return tools.update_gap(
            knowledge_base, gap_id, action, owner, reason, target, text, candidate_id, note
        )

    @mcp.tool(description=TOOLS["recheck_gap"])
    @anticipated
    def recheck_gap(knowledge_base: str, gap_id: str) -> dict:
        """Ask a gap's question again now; it closes only on a document it had
        not seen before, which is named."""

        return tools.recheck_gap(knowledge_base, gap_id)

    @mcp.tool(description=TOOLS["mark_unanswered"])
    @anticipated
    def mark_unanswered(
        knowledge_base: str,
        question: str | None = None,
        interaction_id: str | None = None,
        reason: str | None = None,
        session_id: str | None = None,
    ) -> dict:
        """Mark that an answer did not answer its question (give the question or
        the call's interaction_id); opens or joins its gap and returns it."""

        return tools.mark_unanswered(knowledge_base, question, interaction_id, reason, session_id)
