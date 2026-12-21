from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from pheasant.services.guard_errors import ContentGuardBlocked
from pheasant_capture import service


class HighlightBody(BaseModel):
    exact: str = ""
    text: str | None = None
    prefix: str = ""
    suffix: str = ""
    note: str = ""


class CaptureBody(BaseModel):
    url: str
    title: str = ""
    html: str | None = None
    markdown: str | None = None
    text: str | None = None
    note: str = ""
    highlights: list[HighlightBody] = Field(default_factory=list)
    origin: str = "capture"
    knowledge_base: str | None = None
    private: bool | None = None


class PatchBody(BaseModel):
    private: bool


def guard_refusal(exc: ContentGuardBlocked) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status,
        content={
            "detail": str(exc),
            "code": exc.code,
            "retryable": False,
            "detectors": exc.detectors,
        },
    )


def register_capture_routes(app: FastAPI, *, services: Any) -> None:
    @app.post("/captures", description="Save a page, its note and highlights; one receipt.")
    def create_capture(body: CaptureBody) -> Any:
        request = service.CaptureRequest(
            url=body.url,
            title=body.title,
            html=body.html,
            markdown=body.markdown,
            text=body.text,
            note=body.note,
            highlights=service.highlights_of([h.model_dump() for h in body.highlights]),
            origin=body.origin,
            knowledge_base=body.knowledge_base,
            private=body.private,
        )
        try:
            return service.capture(services, request)
        except ContentGuardBlocked as exc:
            return guard_refusal(exc)

    @app.get("/captures", description="Your captures, newest first.")
    def list_captures(
        origin: str | None = None,
        url: str | None = None,
        knowledge_base: str | None = None,
        limit: int = 50,
    ) -> dict:
        return service.list_captures(
            services, origin=origin, url=url, knowledge_base=knowledge_base, limit=limit
        )

    @app.get("/captures/{capture_id}", description="One capture with highlights and versions.")
    def get_capture(capture_id: str) -> dict:
        return service.get_capture(services, capture_id)

    @app.patch("/captures/{capture_id}", description="Make a capture private or shared.")
    def patch_capture(capture_id: str, body: PatchBody) -> dict:
        return service.set_capture_private(services, capture_id, body.private)

    @app.delete("/captures/{capture_id}", description="Remove a capture from the index.")
    def delete_capture(capture_id: str) -> dict:
        return service.delete_capture(services, capture_id)
