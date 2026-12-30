from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.services import action_sets, agent_talk


class SetBody(BaseModel):
    name: str
    steps: list[dict[str, Any]] = []
    from_list: str | None = None
    about: str = ""
    tab: str = ""


class EditBody(BaseModel):
    version: int | None = None
    name: str | None = None
    about: str | None = None
    tab: str | None = None
    steps: list[dict[str, Any]] | None = None
    on_card: bool | None = None


class ShareBody(BaseModel):
    knowledge_base: str | None = None


class RunBody(BaseModel):
    page: dict[str, Any] | str | None = None
    values: dict[str, Any] = {}
    knowledge_base: str | None = None
    conversation_id: str | None = None
    settings: dict[str, Any] | None = None
    tz: str = "UTC"


def register_action_set_routes(app: FastAPI, services: Any) -> None:
    @app.get(
        "/agent/sets",
        description="Your sets of steps, those shared with you and the ready ones, each with its "
        "steps, its blanks, what you may not do and whether it still runs. tab keeps those of one "
        "tab; away lists the ones you put away.",
    )
    def list_action_sets(tab: str | None = None, away: bool = False) -> dict:
        return action_sets.listing(services, tab, away)

    @app.post(
        "/agent/sets",
        description="Keep steps as a set. Give steps, each with do and its fields, or "
        "from_list: the id of steps you ran, whose open item becomes a blank. A blank is "
        "{company} or "
        "{failed_sources} in place of a value.",
    )
    def save_action_set(body: SetBody) -> dict:
        if body.from_list:
            return action_sets.from_list(services, body.from_list, body.name, body.about)
        draft = action_sets.Draft(body.name, tuple(body.steps), body.about, body.tab)
        return action_sets.save(services, draft)

    @app.get("/agent/sets/{set_id}", description="One set by its id or name, with every version.")
    def read_action_set(set_id: str) -> dict:
        return action_sets.read(services, set_id)

    @app.put(
        "/agent/sets/{set_id}",
        description="Change a set of yours. version is the one you read; a newer one is refused "
        "(409 ACTION_SET_CHANGED). on_card offers it on your agent's own A2A card.",
    )
    def edit_action_set(set_id: str, body: EditBody) -> dict:
        return action_sets.edit(services, set_id, **body.model_dump())

    @app.post(
        "/agent/sets/{set_id}/share",
        description="Let everyone who can open knowledge_base run it with their own rights, or "
        "leave it out to keep the set to yourself.",
    )
    def share_action_set(set_id: str, body: ShareBody) -> dict:
        return action_sets.share(services, set_id, body.knowledge_base)

    @app.delete("/agent/sets/{set_id}", description="Put a set away. It can be brought back.")
    def put_action_set_away(set_id: str) -> dict:
        return action_sets.put_away(services, set_id)

    @app.post("/agent/sets/{set_id}/bring-back", description="Bring back a set you put away.")
    def bring_action_set_back(set_id: str) -> dict:
        return action_sets.bring_back(services, set_id)

    @app.post(
        "/agent/sets/{set_id}/run",
        description="Get a set ready with no AI model. Its blanks come from page or values, such "
        'as {"company": "acme"}. The reply is the card with every step; list follows, presses '
        "and stops it at /agent/lists/{list}, and link opens its approval.",
    )
    def run_action_set(set_id: str, body: RunBody) -> dict:
        return agent_talk.run_set(
            services,
            agent_talk.Say(
                tz=body.tz,
                conversation=body.conversation_id,
                knowledge_base=body.knowledge_base,
                settings=body.settings,
                page=body.page,
                set=set_id,
                values=body.values,
            ),
        )
