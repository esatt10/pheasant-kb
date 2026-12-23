from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from pheasant.services import builder_concepts, fluid, fluid_search, kb_scope


class CompositionSearch(BaseModel):
    composition_v1: Literal[True]
    composition_id: str | None = None
    expression: dict[str, Any] | None = None
    target: dict[str, Any] | None = None
    query: str
    limit: int = 10
    idempotency_key: str | None = None


class ConceptFile(BaseModel):
    origin: str
    id: str
    source: str
    path: str


class ConceptSearch(BaseModel):
    query: str
    depth: Literal["shallow", "deep"]
    knowledge_bases: list[str]
    files: list[ConceptFile]
    limit: int = 10


def register_fluid_search_routes(app: FastAPI, *, services: Any) -> None:
    @app.post("/builder/concepts")
    def search_builder_concepts(request: ConceptSearch) -> dict:
        try:
            service, actor = fluid.builder_context(services)
            return builder_concepts.search(
                service,
                actor,
                request.query,
                request.depth,
                request.knowledge_bases,
                [item.model_dump() for item in request.files],
                request.limit,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/compositions/search")
    def search_composition(request: CompositionSearch) -> dict:
        try:
            service, actor = fluid.builder_context(services)
            bound = kb_scope.requested()
            return fluid_search.search(
                service,
                actor,
                request.composition_id,
                request.query,
                request.limit,
                origins={bound} if bound else None,
                expression=request.expression,
                target=request.target,
                idempotency_key=request.idempotency_key,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
