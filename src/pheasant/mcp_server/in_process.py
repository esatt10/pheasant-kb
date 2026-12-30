from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from pheasant.security.authorization import PermissionDenied, told
from pheasant.services.errors import CommandRefused, ServiceError

HIDDEN = frozenset({"principal", "principal_groups"})
_DOOR: ContextVar[str | None] = ContextVar("pheasant_command_door", default=None)


def door() -> str:
    return _DOOR.get() or "mcp"


@contextmanager
def _through(channel: str) -> Iterator[None]:
    token = _DOOR.set(channel)
    try:
        yield
    finally:
        _DOOR.reset(token)


def _refused(exc: BaseException) -> ServiceError | None:
    from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

    one: BaseException | None = exc
    while one is not None:
        if isinstance(one, PermissionDenied):
            return CommandRefused(told(one))
        if isinstance(one, ServiceError):
            return one
        one = one.__cause__
    if isinstance(exc, ToolError) and not isinstance(exc, UnexpectedToolError):
        return CommandRefused(str(exc))
    return None


def _value(result: Any) -> dict[str, Any]:
    import json

    held = getattr(result, "structured_content", None)
    texts, media = [], []
    for block in getattr(result, "content", None) or ():
        if getattr(block, "type", "") == "text":
            texts.append(block.text)
        else:
            media.append(block.model_dump(mode="json", by_alias=True, exclude_none=True))
    if held is None and texts:
        try:
            held = json.loads(texts[0]) if len(texts) == 1 else {"text": texts}
        except ValueError:
            held = {"text": texts[0]}
    value = held if isinstance(held, dict) else {"result": held}
    return {**value, "media": media} if media else value


class Commands:
    def __init__(self, mcp: Any) -> None:
        self.mcp = mcp

    def _serving(self, work: Any) -> Any:
        import anyio

        from pheasant.mcp_server.kb_endpoints import serving_workspace
        from pheasant.mcp_server.profiles import serving
        from pheasant.telemetry.usage import current_channel

        with _through(current_channel() or "api"), serving(None), serving_workspace():
            return anyio.run(work)

    def listed(self) -> list[dict[str, Any]]:
        from pheasant.mcp_server.tool_marks import REMOVES

        found = []
        for tool in self._serving(self.mcp.list_tools):
            schema = dict(tool.input_schema or {})
            fields = schema.get("properties") or {}
            schema["properties"] = {k: v for k, v in fields.items() if k not in HIDDEN}
            found.append(
                {
                    "name": tool.name,
                    "says": tool.description or "",
                    "schema": schema,
                    "reads": bool(tool.annotations and tool.annotations.read_only_hint),
                    "removes": tool.name in REMOVES,
                }
            )
        return found

    def run(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        async def call() -> Any:
            return await self.mcp.call_tool(name, arguments)

        try:
            return _value(self._serving(call))
        except Exception as exc:
            if (refusal := _refused(exc)) is None:
                raise
            raise refusal from exc
