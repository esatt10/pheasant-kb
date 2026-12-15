"""Named, fixed subsets of the MCP tool surface, each served at its own URL.

``/mcp`` serves every tool, as it always has (rule 8). A profile is a second
URL onto the *same* server that lists and calls a fixed subset of it, so an
agent that needs thirty tools is not handed a hundred and eighty definitions
before its first question:

* ``/mcp/agent`` -- the tools agents use to search, answer, browse, add
  content and follow jobs (:data:`AGENT_CORE_TOOLS`), plus the tools each
  installed extension nominates through ``Extension.mcp_profiles["agent"]``.
* ``/mcp/<extension id>`` -- every tool an installed extension registers,
  plus the few core tools it needs to be useful
  (:data:`EXTENSION_CORE_TOOLS`). Derived from the id; nothing to declare.

Each URL is a fixed list, so ``tools/list`` varies by URL and by the caller's
role and never by connection -- what the 2026-07-28 revision asks of a
server. Role filtering (``authorization.list_only_callable_tools``) still
applies on every URL; a profile only narrows what it starts from.

The profile in force is a :class:`~contextvars.ContextVar` set by the ASGI
endpoint that routes ``/mcp/<profile>`` (:class:`ProfileEndpoint`), the same
way the caller's identity reaches ``tools/list``: the SDK runs each stateless
request in a task created from the request's context. A stdio server has no
URL, so ``pheasant mcp --profile`` pins one for the process.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from pheasant.extensions import installed_extensions

AGENT = "agent"

#: What an agent searching, answering, browsing and adding content calls.
#: Chosen from the tools' purpose; the interaction ledger's per-tool counts
#: are the evidence for changing it. Every name must be a registered tool
#: (:func:`validate`), so this list cannot go stale silently.
AGENT_CORE_TOOLS: tuple[str, ...] = (
    # Search and answer
    "search_context",
    "search_context_batch",
    "ask_knowledge_base",
    "research_knowledge_base",
    "compose_artifact",
    "get_job",
    "wait_for_job",
    "list_activity",
    # Browse
    "list_knowledge_bases",
    "describe_knowledge_base",
    "list_sources",
    "describe_source",
    "browse_source",
    "read_document",
    "describe_document",
    "list_documents",
    # Graph
    "get_graph_neighbors",
    "get_graph_slice",
    "explain_node",
    # Add content
    "add_source",
    "edit_source_urls",
    "submit_documents",
    "sync_source",
    "wait_for_sync",
    "wait_for_visible",
    # Records, saved artifacts and status (artifacts are per knowledge base)
    "record_artifact",
    "save_artifact",
    "list_artifacts",
    "get_artifact",
    "get_region_status",
    # Watch a question: re-answered when its evidence changes, told when lost
    "watch_question",
    "list_watches",
    "unwatch",
    "list_watch_notices",
    # Quality: which files did not read, and the knowledge base's latest report
    "list_quality_issues",
    "get_evaluation_report",
    # Say an answer missed, which feeds the knowledge gaps queue
    "mark_unanswered",
)

#: The core tools every extension URL carries beside the extension's own:
#: which knowledge bases exist, how to follow a job (and everything waiting
#: or running, ``list_activity``), and whether the region is awake.
EXTENSION_CORE_TOOLS: tuple[str, ...] = (
    "list_knowledge_bases",
    "get_job",
    "wait_for_job",
    "list_activity",
    "get_region_status",
)

#: Path segments under ``/mcp`` an extension id must not take: core's own
#: profiles, the ``/mcp/info`` route, ``/mcp/workspace`` (``kb_endpoints.py``),
#: and the names kept for later profiles.
RESERVED = frozenset({AGENT, "admin", "info", "full", "all", "workspace"})

_ACTIVE: ContextVar[str | None] = ContextVar("pheasant_mcp_profile", default=None)


@dataclass(frozen=True)
class Profile:
    name: str
    tools: frozenset[str]
    description: str

    @property
    def path(self) -> str:
        return f"/mcp/{self.name}"


def profiles() -> dict[str, Profile]:
    """Every profile this installation serves, in URL order (agent first)."""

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
        )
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
    """Refuse to start when a profile names a tool nothing registered.

    An extension's own URL is built from its declared permissions, which also
    name its resources, so only the names that must be tools are checked:
    the core lists and what each extension nominated for ``agent``.
    """

    names = set(registered)
    served = profiles()
    required = set(AGENT_CORE_TOOLS) | set(EXTENSION_CORE_TOOLS)
    for extension in installed_extensions():
        for tools in extension.mcp_profiles.values():
            required.update(tools)
    missing = sorted(required - names)
    if missing:
        raise RuntimeError(f"MCP profiles name tools that are not registered: {missing}")
    return served


def active() -> str | None:
    """The profile serving this request, or None for ``/mcp`` (everything)."""

    return _ACTIVE.get()


@contextmanager
def serving(name: str | None) -> Iterator[None]:
    token = _ACTIVE.set(name)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def serve_profiles(mcp: Any, *, default: str | None = None) -> dict[str, Profile]:
    """Narrow ``tools/list`` and ``tools/call`` to the profile in force.

    ``default`` is the profile when no URL chose one (``pheasant mcp
    --profile``). A tool outside the profile is refused by name with the URL
    that serves it, rather than "unknown tool", so an agent that needs it is
    told where to go instead of guessing.
    """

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
        return tools if profile is None else [t for t in tools if t.name in profile.tools]

    async def call_tool(name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        profile = current()
        if profile is not None and name not in profile.tools:
            raise ToolError(
                f"{name} is not served at {profile.path}; connect /mcp for every tool"
                + _owner_hint(name, served)
            )
        return await call(name, arguments, context)

    mcp.list_tools = list_tools
    mcp.call_tool = call_tool
    return served


def _owner_hint(name: str, served: dict[str, Profile]) -> str:
    owners = [p.path for key, p in served.items() if key != AGENT and name in p.tools]
    return f" or {owners[0]}" if owners else ""


class ProfileEndpoint:
    """The streamable-HTTP endpoint, with a profile in force for the request."""

    def __init__(self, app: Any, name: str):
        self.app = app
        self.name = name

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        with serving(self.name):
            await self.app(scope, receive, send)


def mount_profiles(starlette_app: Any, served: dict[str, Profile]) -> None:
    """Add ``/<profile>`` beside the SDK's ``/`` route, onto the same handler.

    One server, one session manager and one lifespan serve every URL; only
    the profile in force differs. Both spellings are routed so the slash-less
    URL a person types is not answered with a redirect.
    """

    from starlette.routing import Route

    root = next(
        route
        for route in starlette_app.router.routes
        if isinstance(route, Route) and route.path == "/"
    )
    for name in served:
        endpoint = ProfileEndpoint(root.endpoint, name)
        for path in (f"/{name}", f"/{name}/"):
            starlette_app.router.routes.append(Route(path, endpoint=endpoint))
