from __future__ import annotations

import asyncio
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from pheasant.extensions import installed_extensions

AGENT = "agent"

AGENT_CORE_TOOLS: tuple[str, ...] = (
    "default_knowledge_base",
    "set_visibility",
    "search_context",
    "search_context_batch",
    "ask_knowledge_base",
    "research_knowledge_base",
    "compose_artifact",
    "get_job",
    "wait_for_job",
    "list_activity",
    "list_knowledge_bases",
    "describe_knowledge_base",
    "list_sources",
    "describe_source",
    "browse_source",
    "read_document",
    "describe_document",
    "list_documents",
    "get_graph_neighbors",
    "get_graph_slice",
    "explain_node",
    "add_source",
    "edit_source_urls",
    "submit_documents",
    "sync_source",
    "wait_for_sync",
    "wait_for_visible",
    "record_artifact",
    "save_artifact",
    "list_artifacts",
    "get_artifact",
    "get_region_status",
    "watch_question",
    "list_watches",
    "unwatch",
    "list_watch_notices",
    "list_quality_issues",
    "get_evaluation_report",
    "mark_unanswered",
)

WORK = "work"
WORK_TOOLS: tuple[str, ...] = (
    "get_brief",
    "search_context",
    "ask_knowledge_base",
    "read_document",
    "leave_findings",
    "flag_finding",
    "open_job",
    "claim_work",
    "list_changes",
)

ME = "me"
MY_TOOLS: tuple[str, ...] = (
    "ask_my_agent",
    "follow_my_agent",
    "stop_my_agent",
    "list_my_agent_actions",
    "list_my_approvals",
)

EXTENSION_CORE_TOOLS: tuple[str, ...] = (
    "list_knowledge_bases",
    "get_job",
    "wait_for_job",
    "list_activity",
    "get_region_status",
)

RESERVED = frozenset({AGENT, WORK, ME, "admin", "info", "full", "all", "workspace"})

_ACTIVE: ContextVar[str | None] = ContextVar("pheasant_mcp_profile", default=None)


@dataclass(frozen=True)
class Profile:
    name: str
    tools: frozenset[str]
    description: str
    unlisted: frozenset[str] = frozenset()

    @property
    def path(self) -> str:
        return f"/mcp/{self.name}"


def profiles() -> dict[str, Profile]:
    extensions = installed_extensions()
    agent = set(AGENT_CORE_TOOLS)
    for extension in extensions:
        agent.update(extension.mcp_profiles.get(AGENT, ()))
    served = {
        AGENT: Profile(
            AGENT,
            frozenset(agent),
            "The tools agents use: search, answer, browse, add content, follow jobs, "
            "watch questions, find saved artifacts, check quality.",
        ),
        ME: Profile(
            ME,
            frozenset((*MY_TOOLS, "action_sets")),
            "Your own pheasant agent: ask it, follow and stop a run, run your sets of steps, see "
            "what it can do and what waits for your approval. Off until an Admin switches it on.",
        ),
        WORK: Profile(
            WORK,
            frozenset(WORK_TOOLS),
            "Nine tools for an agent on a task: the brief, search, answers, findings, "
            "shared jobs and changes.",
            frozenset(
                name for extension in extensions for name in extension.mcp_profiles.get(WORK, ())
            ),
        ),
    }
    for extension in extensions:
        if extension.register_mcp is None:
            continue
        if extension.id in RESERVED:
            raise RuntimeError(
                f"Extension id {extension.id!r} is a reserved MCP path (/mcp/{extension.id})"
            )
        served[extension.id] = Profile(
            extension.id,
            frozenset(extension.mcp_permissions) | frozenset(EXTENSION_CORE_TOOLS),
            f"Every {extension.id} tool, with the core tools it needs.",
        )
    return served


def validate(registered: Iterable[str]) -> dict[str, Profile]:
    names = set(registered)
    served = profiles()
    required = set(AGENT_CORE_TOOLS) | set(WORK_TOOLS) | set(MY_TOOLS) | set(EXTENSION_CORE_TOOLS)
    for extension in installed_extensions():
        for tools in extension.mcp_profiles.values():
            required.update(tools)
    missing = sorted(required - names)
    if missing:
        raise RuntimeError(f"MCP profiles name tools that are not registered: {missing}")
    return served


def active() -> str | None:
    return _ACTIVE.get()


@contextmanager
def serving(name: str | None) -> Iterator[None]:
    token = _ACTIVE.set(name)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def serve_profiles(mcp: Any, *, default: str | None = None) -> dict[str, Profile]:
    from mcp.server.mcpserver.exceptions import ToolError

    served = validate(tool.name for tool in mcp._tool_manager.list_tools())
    if default is not None and default not in served:
        raise RuntimeError(f"Unknown MCP profile {default!r}; served: {sorted(served)}")
    listed = mcp.list_tools
    call = mcp.call_tool

    def current() -> Profile | None:
        name = active() or default
        return served.get(name) if name else None

    async def list_tools() -> list[Any]:
        profile = current()
        tools = await listed()
        if profile is None:
            return [t for t in tools if t.name not in MY_TOOLS]
        return [t for t in tools if t.name in profile.tools]

    async def call_tool(name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        profile = current()
        if profile is None and name in MY_TOOLS:
            raise ToolError(f"{name} is served at /mcp/{ME}")
        if profile is not None and name not in profile.tools | profile.unlisted:
            raise ToolError(
                f"{name} is not served at {profile.path}; connect /mcp for every tool"
                + _owner_hint(name, served)
            )
        return await call(name, arguments, context)

    mcp.list_tools = list_tools
    mcp.call_tool = call_tool
    return served


def _owner_hint(name: str, served: dict[str, Profile]) -> str:
    owners = [
        p.path for key, p in served.items() if key not in (AGENT, WORK, ME) and name in p.tools
    ]
    return f" or {owners[0]}" if owners else ""


class ProfileEndpoint:
    def __init__(self, app: Any, name: str, on: Any = None):
        self.app = app
        self.name = name
        self.on = on

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if self.on is not None and not await asyncio.to_thread(self.on):
            from starlette.responses import JSONResponse

            await JSONResponse({"detail": "Not Found"}, 404)(scope, receive, send)
            return
        with serving(self.name):
            await self.app(scope, receive, send)


def mount_profiles(starlette_app: Any, served: dict[str, Profile], own: Any = None) -> None:
    from starlette.routing import Route

    root = next(
        route
        for route in starlette_app.router.routes
        if isinstance(route, Route) and route.path == "/"
    )
    for name in served:
        endpoint = ProfileEndpoint(root.endpoint, name, own if name == ME else None)
        for path in (f"/{name}", f"/{name}/"):
            starlette_app.router.routes.append(Route(path, endpoint=endpoint))
