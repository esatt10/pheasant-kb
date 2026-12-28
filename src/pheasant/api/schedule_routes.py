from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.services import schedules


class AskBody(BaseModel):
    text: str = ""
    task: str | None = None
    rule: dict[str, Any] | None = None
    tz: str = "UTC"
    sources: list[str] = []
    place: str | None = None
    confirm: str | None = None
    agent: str = ""
    principal: str | None = None

    def ask(self) -> schedules.Ask:
        return schedules.Ask(
            text=self.text,
            task=self.task,
            rule=self.rule,
            tz=self.tz,
            sources=tuple(self.sources),
            place=self.place,
            confirm=self.confirm,
            agent=self.agent,
            principal=self.principal,
        )


class ChangeBody(BaseModel):
    version: int
    action: str = ""
    ask: AskBody | None = None
    principal: str | None = None


def register_schedule_routes(app: FastAPI, services: Any) -> None:
    @app.get("/schedules", description="Your scheduled tasks, with the next and last run of each.")
    def list_schedules(principal: str | None = None) -> dict:
        return schedules.listing(services, principal)

    @app.post(
        "/schedules",
        description="Read a task back as a card first; send the card's confirm to save it.",
    )
    def create_schedule(body: AskBody) -> dict:
        return schedules.create(services, body.ask())

    @app.get("/schedules/asks", description="Whether plain words ask for work later or again.")
    def schedule_asks(text: str) -> dict:
        return {"schedule": services.config.agents.schedules_enabled and schedules.asks(text)}

    @app.post("/schedules/try", description="Run a task once now as your own question.")
    def try_schedule(body: AskBody) -> dict:
        return schedules.try_it(services, body.ask())

    @app.get("/schedules/{schedule_id}", description="One of your scheduled tasks.")
    def get_schedule(schedule_id: str, principal: str | None = None) -> dict:
        return schedules.get(services, schedule_id, principal=principal)

    @app.put(
        "/schedules/{schedule_id}",
        description="Change, pause, resume, approve or keep a task, for the version you read.",
    )
    def change_schedule(schedule_id: str, body: ChangeBody) -> dict:
        return schedules.update(
            services,
            schedule_id,
            body.version,
            action=body.action,
            ask=body.ask.ask() if body.ask else None,
            principal=body.principal,
        )

    @app.post("/schedules/{schedule_id}/run", description="Run an active task now.")
    def run_schedule(schedule_id: str, principal: str | None = None) -> dict:
        return schedules.run_now(services, schedule_id, principal=principal)

    @app.get("/schedules/{schedule_id}/results", description="Past results, newest first.")
    def schedule_results(schedule_id: str, limit: int = 20, principal: str | None = None) -> dict:
        return schedules.results(services, schedule_id, principal=principal, limit=limit)

    @app.delete("/schedules/{schedule_id}", description="Delete a task and its results.")
    def delete_schedule(schedule_id: str, principal: str | None = None) -> dict:
        return schedules.delete(services, schedule_id, principal=principal)
