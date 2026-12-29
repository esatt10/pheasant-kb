from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Response
from pydantic import BaseModel

from pheasant.security.identity import effective_principal
from pheasant.services import agent_actions, agent_sessions, session_settings


class SettingsBody(BaseModel):
    settings: dict[str, Any] = {}
    place: str = agent_sessions.AGENT


class DefaultsBody(BaseModel):
    settings: dict[str, Any] = {}
    locked: list[str] | None = None


class OpenBody(BaseModel):
    reason: str


def register_agent_session_routes(app: FastAPI, services: Any) -> None:
    @app.get(
        "/agent/actions",
        description="Everything the agent can do: the right each needs, its level, how it is "
        "undone and one way to ask for it.",
    )
    def list_agent_actions() -> dict:
        return agent_actions.listing()

    @app.get(
        "/agent/session-settings",
        description="What every new session starts with, and which settings an Admin locked.",
    )
    def session_defaults() -> dict:
        return session_settings.describe(services)

    @app.put(
        "/agent/session-settings",
        description="Set what sessions start with, and lock settings (settings.manage). A null "
        "value goes back to the built-in one; locked replaces the whole list of locks.",
    )
    def change_session_defaults(body: DefaultsBody) -> dict:
        return session_settings.update(
            services, body.settings, body.locked, effective_principal(None)
        )

    @app.get(
        "/agent/sessions",
        description="Your sessions with the agent, newest first. everyone=true lists other "
        "people's too, without their words (security.manage).",
    )
    def list_agent_sessions(
        everyone: bool = False, before: str | None = None, limit: int = 50
    ) -> dict:
        return agent_sessions.listing(services, everyone, before, limit)

    @app.get(
        "/agent/costs",
        description="What the agent cost, by person and by day, week or month (UTC). "
        "everyone=true covers other people too (security.manage), without private "
        "knowledge bases.",
    )
    def agent_costs(by: str = "day", days: int = 30, everyone: bool = False) -> dict:
        return agent_sessions.costs(services, by, days, everyone)

    @app.get(
        "/agent/sessions/export",
        description="The same sessions and steps as a file: jsonl, csv or prov (W3C PROV).",
    )
    def export_agent_sessions(format: str = "jsonl", everyone: bool = False) -> Response:
        text, kind = agent_sessions.export(services, format, everyone)
        name = f"agent-sessions.{'json' if format == 'prov' else format}"
        headers = {"Content-Disposition": f'attachment; filename="{name}"'}
        return Response(text, media_type=kind, headers=headers)

    @app.get(
        "/agent/sessions/{session_id}",
        description="One session, step by step. Another person's shows what was done, not the "
        "words; POST /agent/sessions/{session_id}/open with a reason shows those.",
    )
    def read_agent_session(session_id: str) -> dict:
        return agent_sessions.read(services, session_id)

    @app.post(
        "/agent/sessions/{session_id}/open",
        description="Read the words of another person's session (security.manage). The person "
        "can see who opened it, when and the reason. Private knowledge bases stay closed.",
    )
    def open_agent_session(session_id: str, body: OpenBody) -> dict:
        return agent_sessions.opened(services, session_id, body.reason)

    @app.delete(
        "/agent/sessions/{session_id}/words",
        description="Delete what was said in your session. What was done, when and by whom stays.",
    )
    def forget_agent_session(session_id: str) -> dict:
        return agent_sessions.forget_words(services, session_id)

    @app.get(
        "/agent/sessions/{session_id}/settings",
        description="The settings of this session, with where each value comes from.",
    )
    def read_agent_session_settings(session_id: str) -> dict:
        return agent_sessions.settings(services, session_id)

    @app.put(
        "/agent/sessions/{session_id}/settings",
        description="Change settings for this session only. A null value goes back to the "
        "workspace's. A locked setting is refused (403 SETTING_LOCKED).",
    )
    def change_agent_session_settings(session_id: str, body: SettingsBody) -> dict:
        return agent_sessions.change_settings(
            services, session_id, body.settings, body.place, "api"
        )

    @app.get(
        "/agent/steps/{step_id}",
        description="One step of yours and how it stands now, such as which added sources are "
        "searchable.",
    )
    def read_agent_step(step_id: str) -> dict:
        return agent_sessions.step_of(services, step_id)

    @app.post(
        "/agent/steps/{step_id}/undo",
        description="Take back what one step of yours did, and nothing else.",
    )
    def undo_agent_step(step_id: str) -> dict:
        return agent_sessions.undo(services, step_id)
