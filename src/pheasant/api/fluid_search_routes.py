"""Opt-in composition-scoped search transport."""

from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from pheasant.services import builder_concepts, builder_questions, fluid, fluid_search, kb_scope


class CompositionSearch(BaseModel):
    composition_v1: Literal[True]
    composition_id: str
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


class QuestionScope(BaseModel):
    composition_id: str | None = None
    expression: dict[str, Any] | None = None
    limit: int = 25
    cursor: str | None = None
    query: str | None = None
    target: dict[str, Any] | None = None


class CompanionGet(QuestionScope):
    artifact_id: str


def register_fluid_search_routes(app: FastAPI, *, services: Any) -> None:
    def question_call(operation, request):
        try:
            service, actor = fluid.builder_context(services)
            bound = kb_scope.requested()
            kwargs = {
                "composition_id": request.composition_id,
                "expression": request.expression,
                "origins": {bound} if bound else None,
            }
            if isinstance(request, CompanionGet):
                kwargs["artifact_id"] = request.artifact_id
            else:
                kwargs.update(limit=request.limit, cursor=request.cursor)
                if operation is builder_questions.list_builder_questions:
                    kwargs["query"] = request.query
                    kwargs["target"] = request.target
            return operation(service, actor, **kwargs)
        except ValueError as exc:
            raise HTTPException(
                status_code=409 if "cursor" in str(exc) else 400, detail=str(exc)
            ) from exc

    @app.post("/builder/questions")
    def list_builder_questions(request: QuestionScope) -> dict:
        return question_call(builder_questions.list_builder_questions, request)

    @app.post("/builder/question-companions")
    def list_question_companions(request: QuestionScope) -> dict:
        return question_call(builder_questions.list_question_companions, request)

    @app.post("/builder/question-companions/get")
    def get_question_companion(request: CompanionGet) -> dict:
        return question_call(builder_questions.get_question_companion, request)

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
                idempotency_key=request.idempotency_key,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
