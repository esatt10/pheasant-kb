from collections.abc import Callable
from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.services import run_preview


class PreviewBody(BaseModel):
    source_name: str = ""
    knowledge_base: str | None = None
    mode: str = "incremental"
    targets: list[str] = []
    connection: str | None = None


class RunBody(BaseModel):
    source_name: str
    knowledge_base: str | None = None
    mode: str = "incremental"
    preview_token: str


def register_run_preview_routes(app: FastAPI, *, services: Any, start: Callable) -> None:
    @app.post("/activity/sync-preview")
    def preview(body: PreviewBody) -> dict:
        return run_preview.preview(services, run_preview.SyncPreviewRequest(**body.model_dump()))

    @app.post("/activity/sync-run")
    def run(body: RunBody) -> dict:
        request = run_preview.SyncPreviewRequest(body.source_name, body.knowledge_base, body.mode)
        return run_preview.run(services, request, body.preview_token, start)
