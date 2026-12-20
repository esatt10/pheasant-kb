"""The knowledge gaps queue, over HTTP.

One router per plane, as `api/app.py`'s ceiling comment asks. Each handler
parses the request and calls `services.gaps`; MCP's ``list_gaps``,
``describe_gap``, ``update_gap``, ``recheck_gap`` and ``mark_unanswered`` call
the same functions.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.services import gaps


class GapActionBody(BaseModel):
    action: str
    owner: str | None = None
    reason: str | None = None
    target: str | None = None
    text: str | None = None
    candidate_id: str | None = None
    note: str | None = None
    knowledge_base: str | None = None


class FeedbackBody(BaseModel):
    verdict: str = "not_answered"
    question: str | None = None
    reason: str | None = None
    session_id: str | None = None
    knowledge_base: str | None = None


def _modality() -> str:
    from pheasant.telemetry.interactions import current_modality

    return current_modality() or "api"


def register_gap_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/gaps",
        description=(
            "Questions the region could not answer, grouped, asked-most first.\n"
            "\n"
            "With no ``status``, the gaps still being worked (open, assigned, fix\n"
            "applied). ``enabled: false`` with a ``reason`` when the queue or the\n"
            "interaction ledger it reads is off."
        ),
    )
    def list_gaps(
        status: str | None = None,
        cause: str | None = None,
        sort: str = "demand",
        limit: int = 50,
        offset: int = 0,
        knowledge_base: str | None = None,
    ) -> dict:
        """Questions the region could not answer, grouped, asked-most first.

        With no ``status``, the gaps still being worked (open, assigned, fix
        applied). ``enabled: false`` with a ``reason`` when the queue or the
        interaction ledger it reads is off."""

        return gaps.list_gaps(
            services,
            gaps.GapQuery(
                status=status or None,
                cause=cause or None,
                sort=sort,
                limit=limit,
                offset=offset,
                knowledge_base=knowledge_base,
            ),
        )

    @app.get(
        "/gaps/{gap_id}",
        description="One gap: demand, cause, the questions in it, and its history.",
    )
    def describe_gap(gap_id: str, knowledge_base: str | None = None) -> dict:
        """One gap: demand, cause, the questions in it, and its history."""

        return gaps.describe_gap(services, gap_id, knowledge_base)

    @app.post(
        "/gaps/{gap_id}/actions",
        description=(
            "Work a gap: ``assign``, ``add_source``, ``write_record``,\n"
            "``accept_alias``, ``fix_applied``, ``reject`` (with a reason) or\n"
            "``reopen``. A fix applied is closed by the next re-ask that finds it."
        ),
    )
    def update_gap(gap_id: str, body: GapActionBody) -> dict:
        """Work a gap: ``assign``, ``add_source``, ``write_record``,
        ``accept_alias``, ``fix_applied``, ``reject`` (with a reason) or
        ``reopen``. A fix applied is closed by the next re-ask that finds it."""

        return gaps.update_gap(
            services,
            gaps.GapAction(
                gap_id=gap_id,
                action=body.action,
                owner=body.owner,
                reason=body.reason,
                target=body.target,
                text=body.text,
                candidate_id=body.candidate_id,
                note=body.note,
                knowledge_base=body.knowledge_base,
                transport="api",
            ),
        )

    @app.post(
        "/gaps/{gap_id}/recheck",
        description="Ask the gap's question again now; it closes only if a new document answers.",
    )
    def recheck_gap(gap_id: str, knowledge_base: str | None = None) -> dict:
        """Ask the gap's question again now; it closes only if a new document answers."""

        return gaps.recheck_gap(services, gap_id, knowledge_base)

    @app.post(
        "/interactions/{interaction_id}/feedback",
        description=(
            "Mark an answer as not answering its question.\n"
            "\n"
            "``interaction_id`` names the call (a ledger id, or the UI's answer id);\n"
            "``question`` is read from the ledger when it is not sent. The mark\n"
            "joins its gap at once."
        ),
    )
    def mark_unanswered(interaction_id: str, body: FeedbackBody) -> dict:
        """Mark an answer as not answering its question.

        ``interaction_id`` names the call (a ledger id, or the UI's answer id);
        ``question`` is read from the ledger when it is not sent. The mark
        joins its gap at once."""

        if body.verdict != "not_answered":
            from pheasant.services.errors import InvalidRequest

            raise InvalidRequest("verdict must be not_answered")
        return gaps.mark_unanswered(
            services,
            gaps.UnansweredMark(
                question=body.question,
                interaction_id=interaction_id,
                reason=body.reason,
                session_id=body.session_id,
                modality=_modality(),
                knowledge_base=body.knowledge_base,
            ),
        )
