"""Opt-in scoped entity detail and reviewed correction adapters."""

from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from pheasant.services.fluid_entities import Entities


class Plan(BaseModel):
    knowledge_base: str | None = None
    kind: Literal["merge", "split"]
    entity_id: str
    target_entity_id: str | None = None
    mention_ids: list[str] = Field(default_factory=list)
    reason: str
    expected_revision: int
    idempotency_key: str


class Apply(BaseModel):
    knowledge_base: str | None = None
    preview_token: str


class Undo(BaseModel):
    knowledge_base: str | None = None
    expected_revision: int
    reason: str


def register_fluid_entity_routes(app: FastAPI, *, services: Any) -> None:
    def call(fn):
        try:
            return fn()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/pilot/entities/{entity_id}")
    @app.get("/entities/{entity_id}/detail")
    def detail(entity_id: str, knowledge_base: str | None = None):
        return call(lambda: Entities(services, knowledge_base).detail(entity_id))

    @app.post("/pilot/entity-plans")
    @app.post("/entities/plans")
    def plan(body: Plan):
        return call(
            lambda: Entities(services, body.knowledge_base).plan(
                **body.model_dump(exclude={"knowledge_base"})
            )
        )

    @app.post("/pilot/entity-plans/{operation_id}/apply")
    @app.post("/entities/plans/{operation_id}/apply")
    def apply(operation_id: str, body: Apply):
        return call(
            lambda: Entities(services, body.knowledge_base).apply(operation_id, body.preview_token)
        )

    @app.post("/pilot/entity-operations/{operation_id}/undo")
    @app.post("/entities/operations/{operation_id}/undo")
    def undo(operation_id: str, body: Undo):
        return call(
            lambda: Entities(services, body.knowledge_base).undo(
                operation_id, expected_revision=body.expected_revision, reason=body.reason
            )
        )
