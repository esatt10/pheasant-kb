from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from pheasant.security.authorization import PermissionDenied
from pheasant.services import fluid
from pheasant.services.fluid_canvas import Canvas, Tasks


class BoardCreate(BaseModel):
    id: str


class BoardOperation(BaseModel):
    expected_revision: int
    operation_id: str
    action: dict[str, Any]


class TaskCreate(BaseModel):
    id: str
    composition_id: str | None = None
    composition_ids: list[str] = Field(default_factory=list)
    knowledge_bases: list[str] = Field(default_factory=list)
    ttl_seconds: int = 120


class TaskGeneration(BaseModel):
    expected_generation: int


class TaskExtend(TaskGeneration):
    ttl_seconds: int = 120
    add_composition_ids: list[str] = Field(default_factory=list)
    add_knowledge_bases: list[str] = Field(default_factory=list)


class TaskSearch(TaskGeneration):
    query: str
    limit: int = 10
    idempotency_key: str | None = None


class TaskAsk(TaskGeneration):
    question: str
    limit: int = 3
    idempotency_key: str | None = None


class TaskHistoryCompare(TaskGeneration):
    left_run_id: str
    right_run_id: str


class PromotionPreview(TaskGeneration):
    promotion_id: str
    target_id: str


class PromotionApply(TaskGeneration):
    promotion_id: str
    preview_token: str


class ProposalCreate(BaseModel):
    proposer: str = "agent"
    summary: str
    actions: list[dict[str, Any]]


def register_fluid_canvas_routes(app: FastAPI, *, services: Any) -> None:
    def make(cls):
        service, actor = fluid.builder_context(services)
        return cls(service, actor)

    def call(fn):
        try:
            return fn()
        except PermissionDenied:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/pilot/boards")
    def boards():
        return call(
            lambda: {
                **make(Canvas).list_boards(),
                "shared": fluid.shared_builder_identity(),
            }
        )

    @app.post("/pilot/boards")
    def create_board(body: BoardCreate):
        return call(lambda: make(Canvas).create_board(body.id))

    @app.get("/pilot/boards/{board_id}")
    def board(board_id: str):
        return call(lambda: make(Canvas).get_board(board_id))

    @app.post("/pilot/boards/{board_id}/operations")
    def operation(board_id: str, body: BoardOperation):
        return call(
            lambda: make(Canvas).operate(
                board_id, body.expected_revision, body.operation_id, body.action
            )
        )

    @app.get("/pilot/boards/{board_id}/proposals")
    def proposals(board_id: str):
        return call(lambda: make(Canvas).list_proposals(board_id))

    @app.post("/pilot/boards/{board_id}/proposals")
    def create_proposal(board_id: str, body: ProposalCreate):
        return call(
            lambda: make(Canvas).propose(board_id, body.proposer, body.summary, body.actions)
        )

    @app.post("/pilot/boards/{board_id}/proposals/{proposal_id}/accept")
    def accept_proposal(board_id: str, proposal_id: str):
        return call(lambda: make(Canvas).resolve_proposal(board_id, proposal_id, True))

    @app.post("/pilot/boards/{board_id}/proposals/{proposal_id}/dismiss")
    def dismiss_proposal(board_id: str, proposal_id: str):
        return call(lambda: make(Canvas).resolve_proposal(board_id, proposal_id, False))

    @app.post("/pilot/tasks")
    def create_task(body: TaskCreate):
        return call(
            lambda: make(Tasks).create(
                body.id,
                body.composition_id,
                body.ttl_seconds,
                body.composition_ids,
                body.knowledge_bases,
            )
        )

    @app.get("/pilot/tasks/{task_id}")
    def get_task(task_id: str):
        return call(lambda: make(Tasks).get(task_id))

    @app.post("/pilot/tasks/{task_id}/extend")
    def extend_task(task_id: str, body: TaskExtend):
        return call(
            lambda: make(Tasks).extend(
                task_id,
                body.expected_generation,
                body.ttl_seconds,
                body.add_composition_ids,
                body.add_knowledge_bases,
            )
        )

    @app.post("/pilot/tasks/{task_id}/end")
    def end_task(task_id: str, body: TaskGeneration):
        return call(lambda: make(Tasks).end(task_id, body.expected_generation))

    @app.post("/pilot/tasks/{task_id}/search")
    def search_task(task_id: str, body: TaskSearch):
        return call(
            lambda: make(Tasks).search(
                task_id, body.expected_generation, body.query, body.limit, body.idempotency_key
            )
        )

    @app.post("/pilot/tasks/{task_id}/ask")
    def ask_task(task_id: str, body: TaskAsk):
        return call(
            lambda: make(Tasks).ask(
                task_id, body.expected_generation, body.question, body.limit, body.idempotency_key
            )
        )

    @app.post("/pilot/tasks/{task_id}/promotion-preview")
    def preview_promotion(task_id: str, body: PromotionPreview):
        return call(
            lambda: make(Tasks).preview_promotion(
                task_id, body.expected_generation, body.promotion_id, body.target_id
            )
        )

    @app.post("/pilot/tasks/{task_id}/promotion-apply")
    def apply_promotion(task_id: str, body: PromotionApply):
        return call(
            lambda: make(Tasks).apply_promotion(
                task_id, body.expected_generation, body.promotion_id, body.preview_token
            )
        )

    @app.get("/pilot/tasks/{task_id}/history")
    def list_task_history(task_id: str, generation: int, limit: int = 25):
        return call(lambda: make(Tasks).list_history(task_id, generation, limit))

    @app.get("/pilot/tasks/{task_id}/history/{run_id}")
    def task_history(task_id: str, run_id: str, generation: int):
        return call(lambda: make(Tasks).history(task_id, generation, run_id))

    @app.get("/pilot/tasks/{task_id}/history/{run_id}/replay")
    def task_replay(task_id: str, run_id: str, generation: int):
        return call(lambda: make(Tasks).history(task_id, generation, run_id, replay=True))

    @app.post("/pilot/tasks/{task_id}/history-compare")
    def task_compare(task_id: str, body: TaskHistoryCompare):
        return call(
            lambda: make(Tasks).compare_history(
                task_id, body.expected_generation, body.left_run_id, body.right_run_id
            )
        )

    @app.get("/pilot/tasks/{task_id}/evidence/{run_id}")
    def task_evidence(task_id: str, run_id: str, generation: int):
        return call(lambda: make(Tasks).receipt(task_id, generation, run_id))
