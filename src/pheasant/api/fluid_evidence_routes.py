"""Private current-cut evidence receipt HTTP adapter."""

from typing import Any

from fastapi import FastAPI, HTTPException

from pheasant.services import fluid, fluid_evidence


def register_fluid_evidence_routes(app: FastAPI, *, services: Any) -> None:
    @app.get("/composition-evidence/{run_id}")
    @app.get("/evidence/receipts/{run_id}")
    def get_receipt(run_id: str) -> dict:
        try:
            service, actor = fluid.builder_context(services)
            return fluid_evidence.get(service, actor, run_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/composition-evidence-by-document")
    @app.get("/evidence/by-document")
    def reverse_receipts(origin: str, document_id: str) -> dict:
        try:
            service, actor = fluid.builder_context(services)
            return fluid_evidence.reverse(service, actor, origin, document_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
