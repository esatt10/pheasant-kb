from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.api import agent_stream
from pheasant.security.identity import effective_principal
from pheasant.services import (
    acting,
    agent_scope,
    agent_session,
    agent_settings,
    agent_talk,
    manage_talk,
    prepared,
)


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


class TalkBody(BaseModel):
    text: str = ""
    tz: str = "UTC"
    history: list[dict[str, Any]] = []
    recent: list[dict[str, Any]] = []
    previous: dict[str, Any] | None = None
    sources: list[str] = []
    conversation_id: str | None = None
    answer: bool = True
    principal: str | None = None
    scope: str | None = None
    settings: dict[str, Any] | None = None
    page: dict[str, Any] | str | None = None
    steps: list[dict[str, Any]] = []
    set: str | None = None
    values: dict[str, Any] = {}


class ActionBody(BaseModel):
    action: dict[str, Any]
    code: str
    then: list[dict[str, Any]] = []
    everything: bool = False
    conversation_id: str | None = None
    scope: str | None = None
    knowledge_base: str | None = None


def _said(body: TalkBody, **more: Any) -> agent_talk.Say:
    return agent_talk.Say(
        text=body.text,
        tz=body.tz,
        history=tuple(body.history),
        recent=tuple(body.recent),
        previous=body.previous,
        sources=tuple(body.sources),
        conversation=body.conversation_id,
        answer=body.answer,
        principal=body.principal,
        scope=body.scope,
        settings=body.settings,
        page=body.page,
        steps=tuple(body.steps),
        set=body.set,
        values=body.values,
        **more,
    )


def register_agent_work_routes(app: FastAPI, services: Any) -> None:
    @app.post(
        "/agent/talk",
        description="Say something to the agent. The reply is typed parts plus the same as text; "
        "no text is the opening. answer=false hands a question back instead of answering it. "
        "scope=knowledge_base works only in the request's knowledge base, scope=workspace in "
        "every one you can open. Unset, it is the one the request names, or all. The reply names "
        "its session: send it back as conversation_id. settings changes that session. page says "
        "what is open as kinds and ids, such as sources/source/handbook, in 2 KB at most. steps "
        "are done as given, with no AI model: each is do and its fields. set runs one of your sets "
        "by its id or name, with values for its blanks.",
    )
    def talk_to_agent(body: TalkBody) -> dict:
        return agent_talk.reply(services, _said(body))

    @app.post(
        "/agent/talk/stream",
        description="The same as /agent/talk, as server-sent events. When an Admin switched on "
        "showing the first step early, a step event names each step while the rest is still "
        "being planned: they are only words, and nothing can be pressed yet. The last event is "
        "reply with the whole reply, or error with its code.",
    )
    async def stream_agent_talk(body: TalkBody) -> Any:
        return agent_stream.stream(
            lambda tell: agent_talk.reply(services, _said(body, on_step=tell))
        )

    @app.post(
        "/agent/actions",
        description="Do what an action card from /agent/talk shows. The code is that card's; "
        "if anything it shows has changed since, nothing is done (409 ACTION_CHANGED). "
        "Send its then back too; everything=true goes on through steps that carry no warning. "
        "scope is the one the card was made in, conversation_id the session it was shown in, which "
        "every change needs. The reply names its step; POST "
        "/agent/steps/{step_id}/undo takes it back.",
    )
    def run_agent_action(body: ActionBody) -> dict:
        scope = agent_scope.resolve(services, body.scope, body.knowledge_base)
        with agent_session.bound(body.conversation_id):
            return manage_talk.run(
                services,
                body.action,
                body.code,
                scope,
                body.then,
                body.everything,
                session=body.conversation_id,
            )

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
