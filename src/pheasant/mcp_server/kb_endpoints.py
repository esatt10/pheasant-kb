"""Which knowledge bases an MCP URL serves, and what it tells the agent.

One server answers three kinds of URL:

* ``/mcp`` -- the region, as it always was (rule 8). A tool that takes
  ``knowledge_base`` defaults to the configured one, and any knowledge base
  the caller can see may be named.
* ``/k/<kb>/mcp`` (or ``X-Pheasant-Knowledge-Base``) -- one knowledge base.
  The binding middleware strips the prefix and binds the request
  (``api/knowledge_base_routes.py``); here ``knowledge_base`` is listed as
  optional, filled in on every call that leaves it out, and a call naming
  another knowledge base is refused (``KNOWLEDGE_BASE_NOT_SERVED_HERE``).
* ``/mcp/workspace`` -- every knowledge base the caller can see, or a
  selection with ``?kb=a,b``. Nothing defaults here: a tool that acts on one
  knowledge base must name it (``KNOWLEDGE_BASE_REQUIRED``), because guessing
  the configured one is how an agent's write lands where it never meant. A
  selection of one behaves as that knowledge base's own URL.

Profiles compose with each: ``/k/<kb>/mcp/agent`` and
``/mcp/workspace/agent`` serve the agent tools for one knowledge base and for
the workspace. ``initialize`` sends instructions that say which of these the
agent connected to, read per request like the profile in force
(``profiles.py``): the SDK runs each stateless request in a task created from
the request's context.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs

from pheasant.mcp_server.kb_binding import NAMES_ITS_SUBJECT
from pheasant.services import kb_scope

WORKSPACE = "workspace"
#: The query parameter that selects knowledge bases on ``/mcp/workspace``.
SELECTION_PARAMETER = "kb"


@dataclass(frozen=True)
class Endpoint:
    """What one MCP URL serves: one knowledge base, a selection, or all."""

    kind: str  # "kb" or "workspace"
    knowledge_bases: tuple[str, ...] = ()

    @property
    def single(self) -> str | None:
        """The one knowledge base every call runs in, when there is one."""

        return self.knowledge_bases[0] if len(self.knowledge_bases) == 1 else None


_WORKSPACE: ContextVar[Endpoint | None] = ContextVar("pheasant_mcp_workspace", default=None)


def current() -> Endpoint | None:
    """The endpoint serving this request; None for ``/mcp`` (the region)."""

    workspace = _WORKSPACE.get()
    if workspace is not None:
        return workspace
    bound = kb_scope.requested()
    return Endpoint("kb", (bound,)) if bound else None


@contextmanager
def serving_workspace(selection: tuple[str, ...] = ()) -> Iterator[None]:
    token = _WORKSPACE.set(Endpoint(WORKSPACE, selection))
    try:
        with kb_scope.bind_endpoint_bounds(WORKSPACE, selection):
            yield
    finally:
        _WORKSPACE.reset(token)


@contextmanager
def pinned(knowledge_bases: tuple[str, ...] | None) -> Iterator[None]:
    """A stdio server's endpoint, which has no URL to choose one with.

    None is ``/mcp`` (the region), ``()`` ``/mcp/workspace``, one name
    ``/k/<kb>/mcp`` and several a selection (``pheasant mcp --knowledge-base``,
    ``--workspace``). Set before the server runs, so every task inherits it.
    """

    if knowledge_bases is None:
        yield
    elif len(knowledge_bases) == 1:
        with (
            kb_scope.bound(knowledge_bases[0]),
            kb_scope.bind_endpoint_bounds("kb", knowledge_bases),
        ):
            yield
    else:
        with serving_workspace(knowledge_bases):
            yield


def stdio_selection(knowledge_base: str | None, workspace: str | None, config: Any):
    """``--knowledge-base`` / ``--workspace [a,b]`` as :func:`pinned`'s argument."""

    if knowledge_base and workspace is not None:
        raise SystemExit("Choose --knowledge-base or --workspace, not both.")
    if knowledge_base:
        return (_normal(knowledge_base, config),)
    if workspace is None:
        return None
    return selection_from(f"{SELECTION_PARAMETER}={workspace}", config) if workspace else ()


def selection_from(query: bytes | str, config: Any) -> tuple[str, ...]:
    """``?kb=a,b`` (or ``?kb=a&kb=b``) as knowledge base ids, in order, once each."""

    text = query.decode("latin-1") if isinstance(query, bytes) else query
    names: list[str] = []
    for value in parse_qs(text).get(SELECTION_PARAMETER, []):
        for name in value.split(","):
            name = _normal(name, config)
            if name and name not in names:
                names.append(name)
    return tuple(names)


def _normal(name: Any, config: Any) -> str:
    text = str(name or "").strip()
    if text and text == config.knowledge_base_alias:
        return config.knowledge_base_id
    return text


#: Tools that, on a URL serving several knowledge bases, search across them
#: when a call names none: one retrieval with a share per knowledge base
#: (`services.workspace_search`), not a refusal.
SEARCHES_ACROSS = frozenset({"search_context", "search_context_batch"})


def arguments_for(
    endpoint: Endpoint, tool: str, arguments: dict[str, Any], config: Any
) -> dict[str, Any]:
    """The call's arguments with ``knowledge_base`` filled in or checked.

    Raises a ``ServiceError`` when the call cannot run on this URL.
    """

    from pheasant.services.errors import KnowledgeBaseNotServedHere, KnowledgeBaseRequired

    named = _normal(arguments.get("knowledge_base"), config)
    served = list(endpoint.knowledge_bases)
    many = arguments.get("knowledge_bases")
    if isinstance(many, list) and many:
        if endpoint.kind == "kb" and endpoint.single:
            for item in many:
                norm = _normal(item, config)
                if norm and norm != endpoint.single:
                    raise KnowledgeBaseNotServedHere(norm, [endpoint.single])
        return {**arguments, "knowledge_base": named or ""}
    if not named:
        if endpoint.single is None and tool in SEARCHES_ACROSS:
            # The tool's signature requires one; empty resolves to none named.
            return {**arguments, "knowledge_base": ""}
        if endpoint.single is None:
            raise KnowledgeBaseRequired(tool, served or None)
        return {**arguments, "knowledge_base": endpoint.single}
    if served and named not in served:
        raise KnowledgeBaseNotServedHere(named, served)
    return {**arguments, "knowledge_base": named}


def instructions(base: str, endpoint: Endpoint | None) -> str:
    """The server's instructions for the URL an agent connected to."""

    if endpoint is None:
        return base
    if endpoint.single is not None:
        lead = (
            f"This URL serves the knowledge base {endpoint.single!r}: every call runs there, "
            "so leave knowledge_base out; a call naming another knowledge base is refused."
        )
    elif endpoint.knowledge_bases:
        lead = (
            "This URL serves the knowledge bases "
            + ", ".join(repr(name) for name in endpoint.knowledge_bases)
            + ": search_context and search_context_batch with no knowledge_base search them all "
            "at once; every other call that takes knowledge_base must name one of them."
        )
    else:
        lead = (
            "This URL serves the workspace: every knowledge base you can see "
            "(list_knowledge_bases names them). search_context and search_context_batch "
            "with no knowledge_base search them all at once, each holding a share of the "
            "results, every hit tagged with its knowledge_base. Every other call that takes "
            "knowledge_base must name one."
        )
    return f"{lead} {base}"


def _optional(tool: Any) -> Any:
    """The listed tool with ``knowledge_base`` no longer required."""

    schema = dict(tool.input_schema or {})
    required = [name for name in schema.get("required") or [] if name != "knowledge_base"]
    if required:
        schema["required"] = required
    else:
        schema.pop("required", None)
    return tool.model_copy(update={"input_schema": schema})


def serve_endpoints(mcp: Any, config: Any) -> frozenset[str]:
    """Fill or check ``knowledge_base`` per URL, and send instructions per URL.

    Returns the tools that take ``knowledge_base``. Wraps what
    ``serve_profiles`` left, so a profile narrows first.
    """

    from mcp.server.mcpserver.exceptions import ToolError

    from pheasant.services.errors import ServiceError

    takes = frozenset(
        tool.name
        for tool in mcp._tool_manager.list_tools()
        if "knowledge_base" in (tool.parameters.get("properties") or {})
        and tool.name not in NAMES_ITS_SUBJECT
    )
    listed = mcp.list_tools
    call = mcp.call_tool

    async def list_tools() -> list[Any]:
        tools = await listed()
        endpoint = current()
        if endpoint is None:
            return tools
        optional = takes if endpoint.single is not None else SEARCHES_ACROSS & takes
        return [_optional(tool) if tool.name in optional else tool for tool in tools]

    async def call_tool(name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        endpoint = current()
        if endpoint is not None and name in takes:
            try:
                arguments = arguments_for(endpoint, name, dict(arguments or {}), config)
            except ServiceError as exc:
                raise ToolError(str(exc)) from exc
            if endpoint.single is None and not arguments.get("knowledge_base"):
                with kb_scope.searching_across(endpoint.knowledge_bases):
                    return await call(name, arguments, context)
        return await call(name, arguments, context)

    mcp.list_tools = list_tools
    mcp.call_tool = call_tool
    _instructions_per_url(mcp._lowlevel_server)
    return takes


def _instructions_per_url(server: Any) -> None:
    """Make ``server.instructions`` depend on the URL serving the request.

    The SDK reads the attribute when it answers ``initialize`` (and
    ``server/discover``), inside the request's context, so a property on the
    one instance is enough; the text a caller sets stays the base.
    """

    cls = type(server)
    if getattr(cls, "_pheasant_instructions_per_url", False):
        return
    base = server.__dict__.pop("instructions", None)
    server.__dict__["_pheasant_base_instructions"] = base

    def get(self: Any) -> str | None:
        text = self.__dict__.get("_pheasant_base_instructions")
        return instructions(text, current()) if text else text

    def set_(self: Any, value: str | None) -> None:
        self.__dict__["_pheasant_base_instructions"] = value

    server.__class__ = type(
        cls.__name__,
        (cls,),
        {"instructions": property(get, set_), "_pheasant_instructions_per_url": True},
    )


class WorkspaceEndpoint:
    """The streamable-HTTP endpoint with the workspace (or a selection) in force."""

    def __init__(self, app: Any, config: Any, profile: str | None = None):
        self.app = app
        self.config = config
        self.profile = profile

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        from pheasant.mcp_server.profiles import serving

        selection = selection_from(scope.get("query_string") or b"", self.config)
        with serving_workspace(selection):
            if self.profile is None:
                await self.app(scope, receive, send)
                return
            with serving(self.profile):
                await self.app(scope, receive, send)


def mount_workspace(starlette_app: Any, served: dict[str, Any], config: Any) -> None:
    """Add ``/workspace`` and ``/workspace/<profile>`` onto the SDK's handler."""

    from starlette.routing import Route

    root = next(
        route
        for route in starlette_app.router.routes
        if isinstance(route, Route) and route.path == "/"
    )
    for profile in (None, *served):
        endpoint = WorkspaceEndpoint(root.endpoint, config, profile)
        path = f"/{WORKSPACE}" + (f"/{profile}" if profile else "")
        for spelled in (path, f"{path}/"):
            starlette_app.router.routes.append(Route(spelled, endpoint=endpoint))
