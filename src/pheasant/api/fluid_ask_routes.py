"""Opt-in extractive composition Ask HTTP adapter."""

from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from pheasant.services import fluid, fluid_ask, kb_scope


class CompositionAsk(BaseModel):
    composition_v1: Literal[True]
    composition_id: str | None = None
    expression: dict[str, Any] | None = None
    target: dict[str, Any] | None = None
    question: str
    limit: int = 3
    idempotency_key: str | None = None


def register_fluid_ask_routes(app: FastAPI, *, services: Any) -> None:
    @app.post("/compositions/ask")
    def ask_composition(request: CompositionAsk) -> dict:
        try:
            service, actor = fluid.builder_context(services)
            bound = kb_scope.requested()
            return fluid_ask.ask(
                service,
                actor,
                request.composition_id,
                request.question,
                request.limit,
                origins={bound} if bound else None,
                expression=request.expression,
                target=request.target,
                idempotency_key=request.idempotency_key,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
