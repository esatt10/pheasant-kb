"""Opt-in retained composition evidence history adapters."""

from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from pheasant.services import fluid, fluid_evidence


class Compare(BaseModel):
    left_run_id: str
    right_run_id: str


def register_fluid_evidence_history_routes(app: FastAPI, *, services: Any) -> None:
    def call(fn):
        try:
            service, actor = fluid.builder_context(services)
            return fn(service, actor)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/composition-history")
    @app.get("/evidence/history")
    def list_history(limit: int = 25):
        return call(lambda service, actor: fluid_evidence.list_history(service, actor, limit))

    @app.get("/composition-history/{run_id}")
    @app.get("/evidence/history/{run_id}")
    def history(run_id: str):
        return call(lambda service, actor: fluid_evidence.history(service, actor, run_id))

    @app.get("/composition-history/{run_id}/replay")
    @app.get("/evidence/replay/{run_id}")
    def replay(run_id: str):
        return call(lambda service, actor: fluid_evidence.replay(service, actor, run_id))

    @app.post("/composition-history/compare")
    @app.post("/evidence/compare")
    def compare(body: Compare):
        return call(
            lambda service, actor: fluid_evidence.compare(
                service, actor, body.left_run_id, body.right_run_id
            )
        )
