from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.services import agent_runs, approvals, holding, my_agent


class RunBody(BaseModel):
    text: str = ""
    conversation_id: str | None = None
    scope: str | None = None
    knowledge_base: str | None = None
    settings: dict[str, Any] | None = None
    tz: str = "UTC"
    page: dict[str, Any] | str | None = None
    set: str | None = None
    values: dict[str, Any] = {}


class AddressBody(BaseModel):
    enabled: bool


class DecideBody(BaseModel):
    approve: bool
    everything: bool = False


def register_approval_routes(app: FastAPI, services: Any) -> None:
    @app.get(
        "/approvals",
        description="What your agent asks you to approve. everything=true lists finished ones too.",
    )
    def list_approvals(everything: bool = False) -> dict:
        return approvals.listing(services, everything)

    @app.get(
        "/approvals/{approval_id}",
        description="One approval with every item it names, 200 at a time; send next as after.",
    )
    def read_approval(approval_id: str, after: int = -1) -> dict:
        return approvals.read(services, approval_id, after)

    @app.post(
        "/approvals/{approval_id}",
        description="Approve or decline. Only a signed-in person can approve: a personal key, "
        "the shared key and other agents get 403 PERSON_NEEDED. It works once and lapses after a "
        "day. Items that changed since the card are left alone and named.",
    )
    def decide_approval(approval_id: str, body: DecideBody) -> dict:
        return approvals.decide(services, approval_id, body.approve, body.everything)

    @app.get(
        "/held",
        description="What you deleted that is still kept, and until when.",
    )
    def list_held() -> dict:
        return holding.listing(services)

    @app.post(
        "/held/{hold_id}/restore",
        description="Bring back something you deleted while it is still kept.",
    )
    def restore_held(hold_id: str) -> dict:
        return holding.bring_back(services, hold_id)

    @app.post(
        "/agent/runs",
        description="Say something to your agent and follow it instead of waiting. A change comes "
        "back as state waiting with an approval and its link.",
    )
    def start_agent_run(body: RunBody) -> dict:
        return agent_runs.start(
            services,
            body.text,
            session=body.conversation_id,
            scope=body.scope,
            knowledge_base=body.knowledge_base,
            settings=body.settings,
            tz=body.tz,
            page=body.page,
            set=body.set,
            values=body.values,
        )

    @app.get("/agent/runs", description="Your last runs, newest first.")
    def list_agent_runs() -> dict:
        return agent_runs.listing(services)

    @app.get(
        "/agent/runs/{run_id}",
        description="One run. wait holds the reply up to 55 seconds while it works.",
    )
    def read_agent_run(run_id: str, wait: float = 0.0) -> dict:
        return agent_runs.follow(services, run_id, wait)

    @app.post("/agent/runs/{run_id}/stop", description="Stop a run before its next step.")
    def stop_agent_run(run_id: str) -> dict:
        return agent_runs.stop(services, run_id)

    @app.post(
        "/agent/runs/{run_id}/resume",
        description="Go on with a run that was stopped, failed or was cut off by a restart.",
    )
    def resume_agent_run(run_id: str) -> dict:
        return agent_runs.resume(services, run_id)

    @app.get("/agent/address", description="The private address of your agent, when it is on.")
    def agent_address() -> dict:
        return my_agent.address(services)

    @app.put(
        "/agent/address",
        description="Switch your agent's private A2A address on or off. Each time it is a new "
        "address. Only you find it; it is not found for everyone else.",
    )
    def change_agent_address(body: AddressBody) -> dict:
        return my_agent.set_address(services, body.enabled)
