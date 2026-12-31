from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from pheasant.mcp_server import tool_finder

ALL = "all"
FIND, READ, USE = "find_tools", "use_read_tool", "use_tool"
DOORS = (FIND, READ, USE)
SHORT_PATHS = ("", "/agent", "/workspace", "/workspace/agent")

EVERYDAY: dict[str, tuple[str, tuple[str, ...]]] = {
    "search_context": (
        "Search knowledge bases and return ranked passages with where each came from. No answer "
        "is written.",
        ("query", "knowledge_base", "max_results", "source_name", "path_prefix", "as_of"),
    ),
    "ask_knowledge_base": (
        "Answer a question from the knowledge base, with citations. depth is short, medium or "
        "long; history is earlier [{question, answer}], oldest first; attachments are "
        "submit_documents receipt ids.",
        ("question", "knowledge_base", "depth", "history", "source_name", "attachments"),
    ),
    "read_document": (
        "Read one indexed document whole. chunk_id, from a hit, marks the lines it cites.",
        ("path", "knowledge_base", "source_name", "chunk_id", "page"),
    ),
    "list_knowledge_bases": ("List the knowledge bases you can use.", ("overview",)),
    "list_sources": (
        "List a knowledge base's sources and how their last read went.",
        ("knowledge_base", "status", "limit", "offset"),
    ),
    "wait_for_job": (
        "Wait up to 55 seconds for a background job; call again while timed_out is true.",
        ("job_id", "timeout_seconds"),
    ),
    "create_visual": (
        "Draw a diagram, table or chart from the knowledge base. node_ids, from hits or "
        "citations, draws from exactly those passages.",
        ("request", "knowledge_base", "kind", "node_ids"),
    ),
    "get_image": ("Get an indexed image by its node id.", ("node_id", "knowledge_base")),
    "save_artifact": (
        "Keep a report or files in the knowledge base. files are [{name, language, content}].",
        ("title", "markdown", "knowledge_base", "files", "citations", "visual"),
    ),
}

_SHORT: ContextVar[bool] = ContextVar("pheasant_mcp_front_door", default=False)


@contextmanager
def short(on: bool = True) -> Iterator[None]:
    token = _SHORT.set(on)
    try:
        yield
    finally:
        _SHORT.reset(token)


def split(profile: str | None) -> tuple[str | None, bool]:
    if profile == ALL:
        return None, False
    if profile and profile.endswith(f"/{ALL}"):
        return profile.removesuffix(f"/{ALL}"), False
    return profile, profile in (None, "agent")


def without_null_options(schema: Any) -> Any:
    if isinstance(schema, list):
        return [without_null_options(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key in ("default", "const", "enum", "examples"):
            result[key] = value
        elif key in ("properties", "$defs") and isinstance(value, dict):
            result[key] = {name: without_null_options(sub) for name, sub in value.items()}
        else:
            result[key] = without_null_options(value)
    options = result.get("anyOf")
    if options and {"type": "null"} in options and result.get("default", 0) is None:
        rest = [one for one in options if one != {"type": "null"}]
        del result["default"]
        if len(rest) == 1:
            del result["anyOf"]
            return {**rest[0], **result}
        result["anyOf"] = rest
    return result


def _everyday(tool: Any) -> Any:
    said, shown = EVERYDAY[tool.name]
    schema = without_null_options(tool.input_schema)
    fields = schema.get("properties") or {}
    schema["properties"] = {name: fields[name] for name in shown if name in fields}
    left = len([name for name in fields if name not in shown and name not in tool_finder.HIDDEN])
    if left:
        said = f"{said} {left} more options: {FIND}(names=[{tool.name!r}])."
    return tool.model_copy(update={"description": said, "input_schema": schema})


def _doors(others: int) -> list[Any]:
    from mcp_types import Tool, ToolAnnotations

    call = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "arguments": {"type": "object"}},
        "required": ["name"],
    }
    return [
        Tool(
            name=FIND,
            description=(
                f"Find any of pheasant's {others} other tools by what you want to do: add or sync "
                "sources, submit files, browse, walk the graph, compose, correct, watch, schedule, "
                "manage access, models, usage and more. Each match has its arguments and which "
                "tool to call it with; also names weaker matches. names returns tools in full; "
                "with neither, every name."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "names": {"type": "array", "items": {"type": "string"}},
                    "limit": {"type": "integer", "default": tool_finder.BEST},
                },
            },
            annotations=ToolAnnotations(read_only_hint=True),
        ),
        Tool(
            name=READ,
            description=f"Call a tool {FIND} returned that only reads.",
            input_schema=call,
            annotations=ToolAnnotations(read_only_hint=True),
        ),
        Tool(
            name=USE,
            description=f"Call a tool {FIND} returned that changes something, spends or removes.",
            input_schema=call,
            annotations=ToolAnnotations(read_only_hint=False),
        ),
    ]


def _call_with(tool: Any) -> str:
    return READ if tool_finder.reads(tool) else USE


def find(tools: list[Any], arguments: dict[str, Any]) -> dict[str, Any]:
    from mcp.server.mcpserver.exceptions import ToolError

    query, names = arguments.get("query") or "", arguments.get("names") or []
    names = [names] if isinstance(names, str) else names
    if not isinstance(query, str) or not isinstance(names, list):
        raise ToolError("query is text and names is a list of tool names.")
    held = {tool.name: tool for tool in tools}
    if names:
        if len(names) > tool_finder.MOST_NAMED:
            raise ToolError(f"Name at most {tool_finder.MOST_NAMED} tools at once.")
        found = [_named(held, str(name)) for name in names]
        return {"tools": [tool_finder.whole(tool, _call_with(tool)) for tool in found]}
    if not query.strip():
        return {"names": sorted(held)}
    try:
        limit = max(1, min(int(arguments.get("limit") or tool_finder.BEST), tool_finder.MOST))
    except (TypeError, ValueError) as exc:
        raise ToolError("limit is a whole number.") from exc
    found = tool_finder.ranked(tools, query)
    if not found:
        return {"tools": [], "says": f"Nothing matches. {FIND}() lists every name."}
    also = [tool.name for tool in found[limit : limit + tool_finder.ALSO]]
    told = {"tools": [tool_finder.brief(tool, _call_with(tool)) for tool in found[:limit]]}
    return {**told, "also": also} if also else told


def _named(held: dict[str, Any], name: str) -> Any:
    from mcp.server.mcpserver.exceptions import ToolError

    if name not in held:
        raise ToolError(
            f"You have no tool {name} here.{tool_finder.near(name, held)} "
            f"Search with {FIND}(query=...)."
        )
    return held[name]


def _checked(tool: Any, door: str, arguments: Any) -> dict[str, Any]:
    from mcp.server.mcpserver.exceptions import ToolError

    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            pass
    if arguments is not None and not isinstance(arguments, dict):
        raise ToolError(f"arguments is an object: {tool_finder.signature(tool)}")
    if door == READ and not tool_finder.reads(tool):
        raise ToolError(f"{tool.name} changes something: call it with {USE}.")
    given = dict(arguments or {})
    schema = tool.input_schema or {}
    missing = [one for one in schema.get("required") or [] if one not in given]
    unknown = [one for one in given if one not in (schema.get("properties") or {})]
    if missing or unknown:
        wrong = [f"needs {', '.join(missing)}"] if missing else []
        wrong += [f"does not take {', '.join(unknown)}"] if unknown else []
        raise ToolError(f"{tool.name} {' and '.join(wrong)}. {tool_finder.signature(tool)}")
    return given


def serve_front_door(mcp: Any) -> None:
    listed = mcp.list_tools
    call = mcp.call_tool
    registered = {tool.name for tool in mcp._tool_manager.list_tools()}
    if taken := registered & set(DOORS):
        raise RuntimeError(f"MCP tools take a reserved name: {sorted(taken)}")

    async def list_tools() -> list[Any]:
        tools = await listed()
        if not _SHORT.get():
            return [
                tool.model_copy(update={"input_schema": without_null_options(tool.input_schema)})
                for tool in tools
            ]
        held = {tool.name: tool for tool in tools}
        everyday = [_everyday(held[name]) for name in EVERYDAY if name in held]
        return [*everyday, *_doors(len(held) - len(everyday))]

    async def call_tool(name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        if name not in DOORS or not _SHORT.get():
            return await call(name, arguments, context)
        from mcp_types import CallToolResult, TextContent

        tools, given = await listed(), dict(arguments or {})
        if name == FIND:
            found = find(tools, given)
            text = json.dumps(found, ensure_ascii=False, separators=(",", ":"))
            return CallToolResult(content=[TextContent(type="text", text=text)])
        tool = _named({one.name: one for one in tools}, str(given.get("name") or ""))
        return await call(tool.name, _checked(tool, name, given.get("arguments")), context)

    mcp.list_tools = list_tools
    mcp.call_tool = call_tool


class ShortEndpoint:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        with short():
            await self.app(scope, receive, send)


def mount_front_door(starlette_app: Any) -> None:
    from starlette.routing import Route

    routes = starlette_app.router.routes
    for path in SHORT_PATHS:
        for spelled in (path, f"{path}/") if path else ("/",):
            at = next(i for i, one in enumerate(routes) if getattr(one, "path", None) == spelled)
            whole = routes[at].endpoint
            routes[at] = Route(spelled, endpoint=ShortEndpoint(whole))
        for full in (f"{path}/{ALL}", f"{path}/{ALL}/"):
            routes.append(Route(full, endpoint=whole))
