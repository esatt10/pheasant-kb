from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.security.identity import effective_principal
from pheasant.services import acting, agent_settings, prepared


class SettingsBody(BaseModel):
    mode: str | None = None
    settings: dict[str, Any] | None = None


class PauseBody(BaseModel):
    paused: bool = True
    everyone: bool = False
    principal: str | None = None


class TurnBody(BaseModel):
    on: bool
    principal: str | None = None


class ActBody(BaseModel):
    action: str
    version: int = 1
    digest: str = ""
    edits: dict[str, str] | None = None
    text: str | None = None
    principal: str | None = None


def register_agent_work_routes(app: FastAPI, services: Any) -> None:
    @app.get("/agent/settings", description="The limits for work that runs by itself.")
    def agent_rules() -> dict:
        return agent_settings.describe(services)

    @app.put(
        "/agent/settings",
        description="Change a limit, or switch between off, counting and running.",
    )
    def change_agent_rules(body: SettingsBody) -> dict:
        who = effective_principal(None)
        found = None
        if body.settings:
            found = agent_settings.update(services, body.settings, who)
        if body.mode:
            found = agent_settings.set_mode(services, body.mode, who)
        return found or agent_settings.describe(services)

    @app.get(
        "/agent/comparison", description="Prepared work people saw, beside what was held back."
    )
    def agent_comparison() -> dict:
        return prepared.comparison(services)

    @app.post(
        "/agent/pause",
        description="Pause or resume your own work, or everyone's (settings.manage).",
    )
    def pause_agent(body: PauseBody) -> dict:
        who = acting.person(body.principal)
        if body.everyone:
            agent_settings.pause_all(services, body.paused, who)
            return {"paused": body.paused, "still_running": agent_settings.still_running(services)}
        return agent_settings.pause_person(services, who, body.paused)

    @app.put("/agent/me", description="Turn prepared work on or off for yourself.")
    def turn_agent(body: TurnBody) -> dict:
        return prepared.turn(services, body.on, body.principal)

    @app.get(
        "/prepared",
        description="What is ready for you, the digest and the quiet log, each with why.",
    )
    def list_prepared(principal: str | None = None) -> dict:
        return prepared.overview(services, principal)

    @app.post(
        "/prepared/{item_id}",
        description="Use an item exactly as you read it, or say it is not useful.",
    )
    def act_on_prepared(item_id: str, body: ActBody) -> dict:
        return prepared.act(
            services,
            item_id,
            body.action,
            body.version,
            digest=body.digest,
            edits=body.edits,
            text=body.text,
            principal=body.principal,
        )
