from __future__ import annotations

from typing import Any

from pheasant.security.identity import effective_principal
from pheasant.services import (
    agent_actions,
    agent_sessions,
    approvals,
    holding,
    session_settings,
    workspace_agent,
)
from pheasant.services.errors import InvalidRequest

DOES = (
    "Your agent sessions. action: list (everyone: others' too), "
    "costs (format: day, week, month), read, settings, set_settings, forget_words, open (reason) "
    "with id a session; step, undo with id a step; actions; defaults, set_defaults (settings, "
    "locked); export (jsonl, csv, prov); approvals, approval (id), held, bring_back (id); "
    "workspace_agent."
)


def register(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=DOES)
    @anticipated
    def agent_session(
        action: str = "list",
        id: str | None = None,
        settings: dict[str, Any] | None = None,
        locked: list[str] | None = None,
        reason: str | None = None,
        everyone: bool = False,
        format: str = "jsonl",
    ) -> dict:
        services = tools.services

        def named() -> str:
            if not id:
                raise InvalidRequest(f"{action} needs an id")
            return id

        if action == "list":
            return agent_sessions.listing(services, everyone)
        if action == "costs":
            by = "day" if format == "jsonl" else format
            return agent_sessions.costs(services, by, everyone=everyone)
        if action == "read":
            return agent_sessions.read(services, named())
        if action == "open":
            return agent_sessions.opened(services, named(), reason or "")
        if action == "forget_words":
            return agent_sessions.forget_words(services, named())
        if action == "step":
            return agent_sessions.step_of(services, named())
        if action == "undo":
            return agent_sessions.undo(services, named(), "mcp")
        if action == "actions":
            return agent_actions.listing()
        if action == "settings":
            return agent_sessions.settings(services, named())
        if action == "set_settings":
            held = named()
            return agent_sessions.change_settings(
                services, held, settings or {}, agent_sessions.AGENT, "mcp"
            )
        if action == "defaults":
            return session_settings.describe(services)
        if action == "set_defaults":
            who = effective_principal(None)
            return session_settings.update(services, settings, locked, who)
        if action == "approvals":
            return approvals.listing(services, everyone)
        if action == "approval":
            return approvals.read(services, named())
        if action == "workspace_agent":
            return workspace_agent.describe(services)
        if action == "held":
            return holding.listing(services)
        if action == "bring_back":
            return holding.bring_back(services, named())
        if action == "export":
            text, kind = agent_sessions.export(services, format, everyone)
            return {"format": format, "content_type": kind, "content": text}
        raise InvalidRequest(f"unknown action {action!r}")
