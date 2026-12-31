from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from pheasant.security.authorization import PermissionDenied
from pheasant.services import builder_canvas, builder_models, builder_summary
from pheasant.services.fluid import builder_context, building_context, shared_builder_identity
from pheasant.services.kb_errors import CompositionPlanRefused


class CanvasBody(BaseModel):
    kind: str
    kb: str
    layout: dict[str, Any] | None = None
    expected: int | None = None


class SummaryBody(BaseModel):
    knowledge_base: str
    source: str
    path: str
    id: str


class PlanBody(BaseModel):
    changes: dict[str, dict[str, Any]]
    expected: dict[str, int]
    idempotency_key: str
    bounds: list[tuple[str, str]] | None = None


class ApplyBody(PlanBody):
    preview_token: str


class UnionBody(BaseModel):
    id: str
    origins: list[str]
    expected: int = 0
    idempotency_key: str
    bounds: list[tuple[str, str]] | None = None


class SplitBody(BaseModel):
    id: str
    target_id: str
    source: str
    folder: str
    move: bool = False
    expected: int
    target_expected: int = 0
    idempotency_key: str
    bounds: list[tuple[str, str]] | None = None


class UndoBody(BaseModel):
    idempotency_key: str
    bounds: list[tuple[str, str]] | None = None


def _refused(exc: ValueError) -> ValueError:
    return exc if isinstance(exc, PermissionDenied) else CompositionPlanRefused(str(exc))


def _stable_preview(fluid: Any, actor: str, plan_id: str) -> dict:
    first = fluid.preview(actor, plan_id)
    second = fluid.preview(actor, plan_id)
    if first != second:
        raise ValueError("authorization or content changed during preview")
    return second


def register_fluid_routes(app: FastAPI, *, services: Any) -> None:
    @app.post("/builder/canvas")
    def canvas(body: CanvasBody) -> dict:
        try:
            service, actor = builder_context(services)
            return builder_canvas.canvas(
                service, actor, body.kind, body.kb, body.layout, body.expected
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=409 if "another tab" in str(exc) else 400, detail=str(exc)
            ) from exc

    @app.post("/builder/summary")
    def summarize_file(body: SummaryBody) -> dict:
        try:
            return builder_summary.summarize(
                services, body.knowledge_base, body.source, body.path, body.id
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/scopes")
    def list_scopes() -> dict:
        try:
            fluid, actor = builder_context(services)
            return {"scopes": fluid.list(actor), "shared": shared_builder_identity()}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/scope-plans/union")
    def union(body: UnionBody) -> dict:
        try:
            fluid, actor = building_context(services)
            builder_models.check_names(services, {body.id: None}, {body.id: body.expected})
            plan_id = fluid.plan_union(
                actor, body.id, body.origins, body.expected, body.idempotency_key, body.bounds
            )
            return {
                "plan_id": plan_id,
                "apply_body": fluid.plan_body(actor, plan_id),
                **_stable_preview(fluid, actor, plan_id),
            }
        except ValueError as exc:
            raise _refused(exc) from exc

    @app.post("/scope-plans/split")
    def split(body: SplitBody) -> dict:
        try:
            fluid, actor = building_context(services)
            plan_id = fluid.plan_split(
                actor,
                body.id,
                body.target_id,
                body.source,
                body.folder,
                body.move,
                body.expected,
                body.target_expected,
                body.idempotency_key,
                body.bounds,
            )
            return {
                "plan_id": plan_id,
                "apply_body": fluid.plan_body(actor, plan_id),
                **_stable_preview(fluid, actor, plan_id),
            }
        except ValueError as exc:
            raise _refused(exc) from exc

    @app.post("/scope-operations/{operation_id}/undo")
    def undo(operation_id: str, body: UndoBody) -> dict:
        try:
            fluid, actor = building_context(services)
            return fluid.undo(actor, operation_id, body.idempotency_key, body.bounds)
        except ValueError as exc:
            raise _refused(exc) from exc

    @app.get("/builder/models")
    def models() -> dict:
        try:
            return builder_models.models(services)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/builder/models/{model_id}")
    def remove_model(model_id: str, expected: int) -> dict:
        try:
            return builder_models.remove(services, model_id, expected)
        except ValueError as exc:
            raise _refused(exc) from exc

    @app.post("/scope-plans")
    def plan(body: PlanBody) -> dict:
        try:
            fluid, actor = building_context(services)
            builder_models.check_names(services, body.changes, body.expected)
            plan_id = fluid.plan(
                actor, body.changes, body.expected, body.idempotency_key, body.bounds
            )
            return {"plan_id": plan_id, **_stable_preview(fluid, actor, plan_id)}
        except ValueError as exc:
            raise _refused(exc) from exc

    @app.post("/scope-plans/{plan_id}/apply")
    def apply(plan_id: str, body: ApplyBody) -> dict:
        try:
            fluid, actor = building_context(services)
            bound_id = fluid.plan(
                actor, body.changes, body.expected, body.idempotency_key, body.bounds
            )
            if bound_id != plan_id:
                raise ValueError("plan does not match request")
            return fluid.apply(actor, plan_id, body.preview_token)
        except ValueError as exc:
            raise _refused(exc) from exc

    @app.get("/scopes/{scope_id}/explain")
    def explain(scope_id: str) -> dict:
        try:
            fluid, actor = builder_context(services)
            first = fluid.explain(actor, scope_id)
            second = fluid.explain(actor, scope_id)
            if first != second:
                raise ValueError("authorization or content changed during explain")
            return second
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
