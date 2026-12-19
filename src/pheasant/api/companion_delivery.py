"""Current evidence packages and explicit rights-checked downloads."""

from typing import Literal

from fastapi import HTTPException, Response
from pydantic import BaseModel, Field

from pheasant.services import companion_exports, companion_packages, fluid, kb_scope


class PackageRequest(BaseModel):
    composition_id: str = Field(min_length=1, max_length=256)
    query: str = Field(min_length=1, max_length=4000)
    limit: int = Field(default=10, ge=1, le=100)


class ExportRequest(BaseModel):
    composition_id: str = Field(min_length=1, max_length=256)
    purpose: Literal["okf", "training", "evaluation"]


def register_delivery(app, services):
    @app.post("/builder/question-exports")
    def export_question_companions(request: ExportRequest) -> Response:
        try:
            service, actor = fluid.builder_context(services)
            bound = kb_scope.requested()
            data = companion_exports.export(
                service, actor, request.composition_id, request.purpose, {bound} if bound else None
            )
            return Response(
                content=data,
                media_type="application/zip",
                headers={
                    "Cache-Control": "private, no-store",
                    "Content-Disposition": f'attachment; filename="qa-{request.purpose}.zip"',
                    "X-Content-SHA256": companion_exports.digest(data),
                },
            )
        except ValueError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.post("/builder/packages")
    def find_question_packages(request: PackageRequest) -> dict:
        try:
            service, actor = fluid.builder_context(services)
            bound = kb_scope.requested()
            return companion_packages.search(
                service,
                actor,
                request.composition_id,
                request.query,
                request.limit,
                origins={bound} if bound else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
