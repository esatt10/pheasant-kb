from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.services import step_changes, step_runner


class ListBody(BaseModel):
    do: str
    steps: list[int] | None = None
    skip: list[int] = []
    approval: str | None = None
    step: int | None = None
    values: dict[str, Any] | None = None


def register_step_list_routes(app: FastAPI, services: Any) -> None:
    @app.get(
        "/agent/lists",
        description="Your last lists of steps, newest first: what one card showed and one runner "
        "carried out.",
    )
    def step_lists() -> dict:
        return step_runner.listing(services)

    @app.get(
        "/agent/lists/{list_id}",
        description="One list with every step: what it shows, what it waits for, its state, its "
        "receipt and what is left to press. wait holds the reply up to 55 seconds while it works.",
    )
    def read_step_list(list_id: str, wait: float = 0.0) -> dict:
        return step_runner.follow(services, list_id, wait)

    @app.post(
        "/agent/lists/{list_id}",
        description="do is press, decline, stop, go_on, undo or fix. press runs what the card "
        "shows, or only steps; a step that reaches people, costs money or deletes needs a "
        "signed-in person. approval is the card you saw: an older one is refused. stop ends "
        "before the next step. go_on starts from the first step not done, with steps to try "
        "again and skip to leave out. undo goes backwards. fix gives an unclear step its values.",
    )
    def change_step_list(list_id: str, body: ListBody) -> dict:
        return step_changes.change(
            services,
            list_id,
            body.do,
            steps=body.steps,
            skip=body.skip,
            approval=body.approval,
            step=body.step,
            values=body.values,
        )
