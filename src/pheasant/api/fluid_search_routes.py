"""Opt-in composition-scoped search transport."""

from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from pheasant.services import fluid, fluid_search, kb_scope


class CompositionSearch(BaseModel):
    composition_v1: Literal[True]
    composition_id: str
    query: str
    limit: int = 10


def register_fluid_search_routes(app: FastAPI, *, services: Any) -> None:
    @app.post("/compositions/search")
    def search_composition(request: CompositionSearch) -> dict:
        try:
            service, actor = fluid.from_context(services)
            bound = kb_scope.requested()
            return fluid_search.search(
                service,
                actor,
                request.composition_id,
                request.query,
                request.limit,
                origins={bound} if bound else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
