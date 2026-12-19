"""Opt-in composition-scoped search transport."""

from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from pheasant.services import builder_concepts, builder_questions, fluid, fluid_search, kb_scope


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


class QuestionScope(BaseModel):
    composition_id: str | None = None
    expression: dict[str, Any] | None = None
    limit: int = 25
    cursor: str | None = None
    query: str | None = None
    target: dict[str, Any] | None = None


class CompanionGet(QuestionScope):
    artifact_id: str


class QuestionInspect(QuestionScope):
    question_id: str


class QuestionJob(QuestionScope):
    artifact_ids: list[str]
    action: Literal["retry", "request_more"]
    idempotency_key: str


def register_fluid_search_routes(app: FastAPI, *, services: Any) -> None:
    from pheasant.api.companion_delivery import register_delivery

    register_delivery(app, services)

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
                status_code=409 if "cursor" in str(exc) else 400,
                detail={"code": "stale_cursor", "message": str(exc), "refresh": True}
                if "cursor" in str(exc)
                else str(exc),
            ) from exc

    @app.post("/builder/questions")
    def list_builder_questions(request: QuestionScope) -> dict:
        return question_call(builder_questions.list_builder_questions, request)

    @app.post("/builder/question-rollup")
    def question_rollup(request: QuestionScope) -> dict:
        return question_call(builder_questions.list_builder_questions, request)

    @app.post("/builder/question-companions/inspect")
    def inspect_question(request: QuestionInspect) -> dict:
        try:
            service, actor = fluid.builder_context(services)
            bound = kb_scope.requested()
            return builder_questions.inspect_question(
                service,
                actor,
                request.question_id,
                request.composition_id,
                request.expression,
                origins={bound} if bound else None,
                target=request.target,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def current_kb_scope():
        kb = kb_scope.resolve(services)
        return {"type": "leaf", "kb": kb}, {kb}

    @app.post("/question-companion-jobs")
    def start_question_companion_job(request: QuestionJob) -> dict:
        try:
            service, actor = fluid.builder_context(services)
            bound = kb_scope.requested()
            return builder_questions.start_job(
                service,
                actor,
                request.artifact_ids,
                request.action,
                request.idempotency_key,
                request.composition_id,
                request.expression,
                origins={bound} if bound else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/question-companion-jobs/{job_id}")
    def get_question_companion_job(job_id: str) -> dict:
        try:
            service, actor = fluid.builder_context(services)
            expression, origins = current_kb_scope()
            return builder_questions.get_job(
                service, actor, job_id, expression=expression, origins=origins
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/question-companion-jobs")
    def list_question_companion_jobs() -> dict:
        try:
            service, actor = fluid.builder_context(services)
            expression, origins = current_kb_scope()
            return builder_questions.list_jobs(
                service, actor, expression=expression, origins=origins
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/question-companion-jobs/{job_id}/cancel")
    def cancel_question_companion_job(job_id: str) -> dict:
        try:
            service, actor = fluid.builder_context(services)
            expression, origins = current_kb_scope()
            return builder_questions.cancel_job(
                service, actor, job_id, expression=expression, origins=origins
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/question-companions/{question_id}")
    def inspect_current_question(question_id: str) -> dict:
        try:
            service, actor = fluid.builder_context(services)
            expression, origins = current_kb_scope()
            return builder_questions.inspect_question(
                service, actor, question_id, expression=expression, origins=origins
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/documents/{artifact_id:path}/question-companions")
    def document_question_companion(artifact_id: str) -> dict:
        try:
            service, actor = fluid.builder_context(services)
            expression, origins = current_kb_scope()
            return builder_questions.get_question_companion(
                service, actor, artifact_id, expression=expression, origins=origins
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/documents/{artifact_id:path}/question-companions/history")
    def document_question_history(artifact_id: str) -> dict:
        try:
            service, actor = fluid.builder_context(services)
            expression, origins = current_kb_scope()
            return builder_questions.companion_history(
                service, actor, artifact_id, expression=expression, origins=origins
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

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
                expression=request.expression,
                target=request.target,
                idempotency_key=request.idempotency_key,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
