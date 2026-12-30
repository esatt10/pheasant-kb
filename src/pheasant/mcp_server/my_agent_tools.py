from __future__ import annotations

from typing import Any

from pheasant.services import agent_actions, agent_runs, approvals, my_agent

DOES = {
    "ask_my_agent": (
        "Ask your pheasant agent a question, or tell it what to do, in plain words. It works with "
        "your rights in every knowledge base you can open. Waits up to wait seconds (55 at most) "
        "and returns the run: its state, text, receipt and session. Send session back to go on. "
        "State waiting means a person must press the approval at link; give them that link. "
        'settings changes this session, such as {"web": "on"}. page says what "this" is, such as '
        "sources/source/handbook."
    ),
    "follow_my_agent": (
        "One run by its id, waiting up to wait seconds for it to end. Without an id, your runs."
    ),
    "stop_my_agent": (
        "Stop a run before its next step. What is done stays done. resume goes on with a stopped "
        "or failed one."
    ),
    "list_my_agent_actions": (
        "What the agent can do: each action with its level, right, undo, cost and an example to "
        "say. Without about, their names by area."
    ),
    "list_my_approvals": (
        "What waits for your approval, each with its link, or one by its id with every item. Only "
        "you, signed in, can approve."
    ),
}


def register(mcp: Any, tools: Any, anticipated: Any) -> None:
    services = tools.services
    mcp.pheasant_own_tools = lambda: my_agent.tools_on(services)

    @mcp.tool(description=DOES["ask_my_agent"])
    @anticipated
    def ask_my_agent(
        text: str,
        session: str | None = None,
        settings: dict[str, Any] | None = None,
        page: str | None = None,
        tz: str = "UTC",
        wait: float = 30,
    ) -> dict:
        from pheasant.services import kb_scope

        my_agent.require_tools(services)
        here = kb_scope.requested()
        run = agent_runs.start(
            services,
            text,
            session=session,
            scope="knowledge_base" if here else "workspace",
            knowledge_base=here,
            settings=settings,
            channel="mcp",
            tz=tz,
            page=page,
        )
        return agent_runs.follow(services, run["id"], wait)

    @mcp.tool(description=DOES["follow_my_agent"])
    @anticipated
    def follow_my_agent(run: str | None = None, wait: float = 30) -> dict:
        my_agent.require_tools(services)
        return agent_runs.follow(services, run, wait) if run else agent_runs.listing(services)

    @mcp.tool(description=DOES["stop_my_agent"])
    @anticipated
    def stop_my_agent(run: str, resume: bool = False) -> dict:
        my_agent.require_tools(services)
        return (agent_runs.resume if resume else agent_runs.stop)(services, run)

    @mcp.tool(description=DOES["list_my_agent_actions"])
    @anticipated
    def list_my_agent_actions(about: str = "") -> dict:
        my_agent.require_tools(services)
        return agent_actions.listing(about) if about.strip() else agent_actions.by_area()

    @mcp.tool(description=DOES["list_my_approvals"])
    @anticipated
    def list_my_approvals(id: str | None = None) -> dict:
        my_agent.require_tools(services)
        return approvals.read(services, id) if id else approvals.listing(services)
