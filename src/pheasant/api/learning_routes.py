from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.services import corrections, document_uses, unanswered


class PageBody(BaseModel):
    source: str
    path: str


class CorrectionBody(BaseModel):
    correct: str
    question: str | None = None
    wrong: str | None = None
    documents: list[PageBody] = []
    target: dict[str, Any] | None = None
    note: str | None = None
    answer_id: str | None = None
    knowledge_base: str | None = None


class DraftBody(BaseModel):
    said: str = ""
    question: str | None = None
    answer: str | None = None
    answer_id: str | None = None
    documents: list[PageBody] = []
    knowledge_base: str | None = None


class UndoBody(BaseModel):
    note: str | None = None
    knowledge_base: str | None = None


class DecisionBody(BaseModel):
    action: str
    knowledge_base: str | None = None


class UndoMarkBody(BaseModel):
    feedback_id: str | None = None
    interaction_id: str | None = None
    knowledge_base: str | None = None


def register_learning_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/corrections",
        description="The ledger of corrections, newest first. as_of reads it as it was then.",
    )
    def list_corrections(
        state: str | None = None,
        source_name: str | None = None,
        path: str | None = None,
        as_of: str | None = None,
        limit: int = 50,
        offset: int = 0,
        knowledge_base: str | None = None,
    ) -> dict:
        query = corrections.CorrectionQuery(
            state, source_name, path, as_of, limit, offset, knowledge_base
        )
        return corrections.listing(services, query)

    @app.post(
        "/corrections",
        description="Give the right answer. Search and answers use it from now on; a target also "
        "changes that field, such as a GTM company's.",
    )
    def add_correction(body: CorrectionBody) -> dict:
        return corrections.add(
            services,
            corrections.CorrectionRequest(
                correct=body.correct,
                question=body.question,
                wrong=body.wrong,
                documents=tuple(page.model_dump() for page in body.documents),
                target=body.target,
                note=body.note,
                answer_id=body.answer_id,
                channel="chat",
                knowledge_base=body.knowledge_base,
            ),
        )

    @app.post(
        "/corrections/draft",
        description="What a correction would change, filled in for a person to check.",
    )
    def draft_correction(body: DraftBody) -> dict:
        asked = corrections.Asked(
            body.said,
            body.question,
            body.answer,
            body.answer_id,
            tuple(page.model_dump() for page in body.documents),
            body.knowledge_base,
        )
        return corrections.draft(services, asked)

    @app.post(
        "/corrections/{correction_id}/undo",
        description="Undo a correction. The ledger keeps both; earlier as_of reads still see it.",
    )
    def undo_correction(correction_id: str, body: UndoBody) -> dict:
        return corrections.undo(services, correction_id, body.knowledge_base, body.note)

    @app.post(
        "/corrections/{correction_id}/decision",
        description="Accept or reject a correction an agent proposed.",
    )
    def decide_correction(correction_id: str, body: DecisionBody) -> dict:
        return corrections.decide(services, correction_id, body.action, body.knowledge_base)

    @app.get(
        "/feedback",
        description="Answers marked unanswered, newest first, with who undid which.",
    )
    def list_marks(
        undone: bool | None = None, limit: int = 50, knowledge_base: str | None = None
    ) -> dict:
        return unanswered.marks(services, unanswered.MarkQuery(undone, limit, knowledge_base))

    @app.post(
        "/feedback/undo",
        description="Undo an unanswered mark, by its id or its answer's. Web pages left out "
        "because of it come back.",
    )
    def undo_mark(body: UndoMarkBody) -> dict:
        return unanswered.undo(services, body.feedback_id, body.interaction_id, body.knowledge_base)

    @app.get(
        "/usage/sources",
        description="How often each source, or each document of source_name, or one path was "
        "found by searches, used in answers and opened, by day.",
    )
    def source_usage(
        source_name: str | None = None,
        path: str | None = None,
        days: int = 30,
        sort: str = "cited",
        limit: int = 50,
        offset: int = 0,
        knowledge_base: str | None = None,
    ) -> dict:
        query = document_uses.UseQuery(source_name, path, days, sort, limit, offset, knowledge_base)
        return document_uses.usage(services, query)
