from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from pheasant.api.artifact_routes import _send, channel
from pheasant.services import draft_fixes, drafts
from pheasant.services.draft_store import Caller


class DraftBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    principal: str | None = None
    principal_groups: list[str] | None = None
    session_id: str | None = None
    expected_revision: int | None = None


class CreateDraftBody(DraftBody):
    request: str = ""
    title: str | None = None
    answer_id: str | None = None
    text: str | None = None
    outline: list[dict[str, Any] | str] | None = None
    answers: dict[str, Any] | None = None
    latitude: str | None = None
    skip_questions: bool = False
    wait: bool = False
    visibility: str = "org"
    conversation_id: str | None = None
    source_names: list[str] | None = None
    path_prefix: str | None = None


class BriefBody(DraftBody):
    answers: dict[str, Any]
    confirm: bool = False


class OutlineBody(DraftBody):
    sections: list[dict[str, Any] | str]


class WriteBody(DraftBody):
    sections: list[str] | None = None
    additions_only: bool = False
    wait: bool = False


class CheckBody(DraftBody):
    force: bool = False


class PatchDraftBody(DraftBody):
    title: str | None = None
    section: str | None = None
    markdown: str | None = None
    heading: str | None = None


class FixBody(DraftBody):
    action: str
    text: str | None = None
    instruction: str | None = None


def register_draft_routes(app: FastAPI, *, services: Any) -> None:
    def caller(body: DraftBody, request: Request) -> Caller:
        return Caller(
            principal=body.principal,
            groups=body.principal_groups,
            credential=app.state.session_keys.get(body.session_id),
            jobs=app.state.jobs,
            channel=channel(request),
        )

    @app.get("/drafts", description="Drafts, newest edit first (`services.drafts.listing`).")
    def list_drafts(limit: int = 20, principal: str | None = None) -> dict:
        return drafts.listing(services, Caller(principal=principal), limit=limit)

    @app.post(
        "/drafts",
        description=(
            "Start a draft from a request, an outline or an answer (`services.drafts.create`). "
            "Returns its questions, assumptions and outline; nothing is written until "
            "`/drafts/{draft_id}/write`, or at once with skip_questions."
        ),
    )
    def create_draft(body: CreateDraftBody, request: Request) -> dict:
        return drafts.create(
            services,
            drafts.NewDraft(
                request=body.request,
                title=body.title,
                answer_id=body.answer_id,
                text=body.text,
                outline=body.outline,
                answers=body.answers or {},
                latitude=body.latitude,
                skip_questions=body.skip_questions,
                wait=body.wait,
                visibility=body.visibility,
                conversation_id=body.conversation_id,
                within={"source_names": body.source_names, "path_prefix": body.path_prefix},
            ),
            caller(body, request),
        )

    @app.get(
        "/drafts/forms",
        description="The intents, their sections, and the creativity levels a draft can take.",
    )
    def draft_forms() -> dict:
        return drafts.catalog()

    @app.get("/drafts/schema", description="The JSON Schema of an exported draft.json.")
    def draft_schema() -> dict:
        return drafts.schema()

    @app.get("/drafts/{draft_id}", description="One draft, as it stands (`services.drafts.get`).")
    def get_draft(draft_id: str, principal: str | None = None) -> dict:
        return drafts.get(services, draft_id, Caller(principal=principal))

    @app.patch(
        "/drafts/{draft_id}",
        description=(
            "Rename a draft, or replace one section's text with Markdown. `[n]` cites source n."
        ),
    )
    def edit_draft(draft_id: str, body: PatchDraftBody, request: Request) -> dict:
        who = caller(body, request)
        expected = body.expected_revision
        if body.section is None:
            return drafts.retitle(services, draft_id, body.title or "", who, expected=expected)
        return drafts.put_section(
            services,
            draft_id,
            body.section,
            body.markdown or "",
            who,
            heading=body.heading,
            expected=expected,
        )

    @app.post(
        "/drafts/{draft_id}/brief",
        description=(
            "Answer the draft's questions, or change its intent, reader, scope or latitude. A "
            "stricter latitude lists what it would remove until confirm is true."
        ),
    )
    def answer_draft(draft_id: str, body: BriefBody, request: Request) -> dict:
        return drafts.answer(
            services,
            draft_id,
            body.answers,
            caller(body, request),
            confirm=body.confirm,
            expected=body.expected_revision,
        )

    @app.put(
        "/drafts/{draft_id}/outline",
        description="Add, rename, reorder or remove sections: the outline as it should be.",
    )
    def outline_draft(draft_id: str, body: OutlineBody, request: Request) -> dict:
        return drafts.outline(
            services,
            draft_id,
            body.sections,
            caller(body, request),
            expected=body.expected_revision,
        )

    @app.post(
        "/drafts/{draft_id}/write",
        description=(
            "Approve the outline and write it, or write the named sections again. Runs in the "
            "background unless wait is true; follow the draft's status or the returned job."
        ),
    )
    def write_draft(draft_id: str, body: WriteBody, request: Request) -> dict:
        return drafts.write(
            services,
            draft_id,
            caller(body, request),
            sections=body.sections,
            additions_only=body.additions_only,
            wait=body.wait,
            expected=body.expected_revision,
        )

    @app.post(
        "/drafts/{draft_id}/check",
        description="Check every sentence against its passages; returns claims and what is weak.",
    )
    def check_draft(draft_id: str, body: CheckBody, request: Request) -> dict:
        return drafts.check(services, draft_id, caller(body, request), force=body.force)

    @app.post(
        "/drafts/{draft_id}/sentences/{sentence_id}/fix",
        description=f"Fix one sentence: {', '.join(draft_fixes.ACTIONS)}.",
    )
    def fix_sentence(draft_id: str, sentence_id: str, body: FixBody, request: Request) -> dict:
        return draft_fixes.fix(
            services,
            draft_id,
            sentence_id,
            body.action,
            caller(body, request),
            text=body.text,
            instruction=body.instruction,
            expected=body.expected_revision,
        )

    @app.post("/drafts/{draft_id}/undo", description="Take back the last change to a draft.")
    def undo_draft(draft_id: str, body: DraftBody, request: Request) -> dict:
        return drafts.undo(
            services, draft_id, caller(body, request), expected=body.expected_revision
        )

    @app.post(
        "/drafts/{draft_id}/versions",
        description="Save this revision as six files and index one copy of it.",
    )
    def save_draft_version(draft_id: str, body: DraftBody, request: Request) -> dict:
        return drafts.save_version(
            services, draft_id, caller(body, request), expected=body.expected_revision
        )

    @app.get(
        "/drafts/{draft_id}/export",
        description="The draft as json, md, html, pdf, docx, pptx or a zip of them.",
    )
    def export_draft(
        draft_id: str,
        format: str = "html",  # noqa: A002 - the public parameter's name
        principal: str | None = None,
    ) -> Response:
        rendered = drafts.export(services, draft_id, Caller(principal=principal), format)
        return _send(rendered, attachment=True)
