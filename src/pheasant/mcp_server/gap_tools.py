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

    @mcp.tool()
    @anticipated
    def list_gaps(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        status: str | None = None,
        cause: str | None = None,
        sort: str = "demand",
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """List the questions this knowledge base could not answer, grouped.

        A gap is one question asked in several wordings that got no results,
        an answer that cited nothing, or an answer someone marked as not
        answered. Each has its demand over the window (asks, people, surfaces),
        a cause (missing, unreadable, vocabulary, weak_answer, pending), a
        status (open, assigned, fix_applied, closed, rejected) and an owner.
        status filters; with none, the gaps still being worked. sort is
        demand, recent or oldest. enabled is false, with a reason, when the
        queue or the interaction ledger it reads is off. A gap closes only when
        a re-ask after a sync finds a new document that answers it.
        """

        return tools.list_gaps(knowledge_base, status, cause, sort, limit, offset)

    @mcp.tool()
    @anticipated
    def describe_gap(knowledge_base: str, gap_id: str) -> dict:
        """Describe one knowledge gap: its demand, cause with evidence, the
        questions grouped into it, its history, and the actions open to you."""

        return tools.describe_gap(knowledge_base, gap_id)

    @mcp.tool()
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
        """Work a knowledge gap.

        action is one of: assign (owner), add_source (target: a URL, folder or
        repository, added like add_source), write_record (text: an artifact
        record that answers it), accept_alias (candidate_id, defaulting to the
        one its cause names), fix_applied (note), reject (reason, required:
        the gap reopens only if asked twice as often again) or reopen. A fix
        leaves the gap at fix_applied; the next re-ask that finds a new
        document closes it. Needs artifacts.manage.
        """

        return tools.update_gap(
            knowledge_base, gap_id, action, owner, reason, target, text, candidate_id, note
        )

    @mcp.tool()
    @anticipated
    def recheck_gap(knowledge_base: str, gap_id: str) -> dict:
        """Ask a gap's question again now, as its latest asker would.

        Closes the gap, naming the document, only when a document it has not
        already seen answers it; otherwise records the check. Re-asks also run
        by themselves after every sync that changes a source."""

        return tools.recheck_gap(knowledge_base, gap_id)

    @mcp.tool()
    @anticipated
    def mark_unanswered(
        knowledge_base: str,
        question: str | None = None,
        interaction_id: str | None = None,
        reason: str | None = None,
        session_id: str | None = None,
    ) -> dict:
        """Say that an answer from this knowledge base did not answer its question.

        Give the question, or the interaction_id of the call (its question is
        then read from the ledger). The mark joins the gap for that question,
        or opens one, at once, and returns it."""

        return tools.mark_unanswered(knowledge_base, question, interaction_id, reason, session_id)
