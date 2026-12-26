from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

TOOLS_TTL_SECONDS = 300.0

_IN_PROCESS: dict[str, Any] = {}
_TOOLS: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_LOCK = threading.Lock()


class LiveCallFailed(RuntimeError):
    def __init__(self, message: str, *, outcome: str = "error"):
        super().__init__(message)
        self.outcome = outcome


def register_in_process(endpoint: str, server: Any) -> None:
    with _LOCK:
        _IN_PROCESS[endpoint] = server
        _TOOLS.pop(endpoint, None)


def unregister_in_process(endpoint: str) -> None:
    with _LOCK:
        _IN_PROCESS.pop(endpoint, None)
        _TOOLS.pop(endpoint, None)


def forget_tools(endpoint: str | None = None) -> None:
    with _LOCK:
        if endpoint is None:
            _TOOLS.clear()
        else:
            _TOOLS.pop(endpoint, None)


def settings_of(source: Any) -> Any:
    from pheasant.config.live_sources import LiveSourceSettings

    return getattr(source, "live", None) or LiveSourceSettings()


def adapter_of(source: Any) -> str:
    settings = getattr(source, "live", None)
    adapter = getattr(settings, "adapter", "auto") or "auto"
    if adapter != "auto":
        return adapter
    endpoint = endpoint_of(source)
    if endpoint.endswith("/.well-known/agent-card.json"):
        return "a2a"
    return "api_search" if "{query}" in endpoint else "mcp"


def timeout_of(source: Any, default: float, *, patient: bool = False) -> float:
    given = settings_of(source).timeout_seconds
    if given:
        return float(given)
    if patient and adapter_of(source) == "a2a":
        from pheasant.federation.a2a_agent import PATIENCE_SECONDS

        return max(PATIENCE_SECONDS, float(default))
    return float(default)


def endpoint_of(source: Any) -> str:
    return str(getattr(source.connector, "api_endpoint", None) or "").strip()


def headers_of(source: Any) -> dict[str, str]:
    from pheasant.sync.connectors import ConnectorUnavailable, source_request_headers

    try:
        return source_request_headers(source)
    except ConnectorUnavailable as exc:
        raise LiveCallFailed(str(exc), outcome="not_connected") from exc


def check_endpoint(endpoint: str) -> str:
    scheme = urlparse(endpoint).scheme.lower()
    if scheme == "inproc" or scheme in {"http", "https"}:
        return endpoint
    raise ValueError(f"a live source's address must be an http(s) URL (got {endpoint!r})")


def list_tools(source: Any, timeout: float) -> list[dict[str, Any]]:
    endpoint = endpoint_of(source)
    with _LOCK:
        cached = _TOOLS.get(endpoint)
    if cached is not None and time.monotonic() - cached[0] < TOOLS_TTL_SECONDS:
        return cached[1]
    tools = _run(_list_tools(source), timeout)
    with _LOCK:
        _TOOLS[endpoint] = (time.monotonic(), tools)
    return tools


def call_tool(source: Any, tool: str, arguments: dict[str, Any], timeout: float) -> Any:
    return _run(_call_tool(source, tool, arguments), timeout)


def _client(source: Any) -> Any:
    from mcp import Client

    endpoint = check_endpoint(endpoint_of(source))
    with _LOCK:
        server = _IN_PROCESS.get(endpoint)
    if server is not None:
        return Client(server)
    if endpoint.startswith("inproc://"):
        raise LiveCallFailed(f"no in-process server is registered at {endpoint}")
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

    from pheasant.federation import acl as live_acl

    headers = (
        live_acl.resolve_delegated_headers(source)
        if getattr(settings_of(source), "auth_mode", "shared") == "delegated"
        else headers_of(source)
    )
    http = create_mcp_http_client(headers=headers)
    return Client(streamable_http_client(endpoint, http_client=http))


async def _list_tools(source: Any) -> list[dict[str, Any]]:
    async with _client(source) as client:
        listed = await client.list_tools()
    return [
        {
            "name": tool.name,
            "description": tool.description or "",
            "input_schema": dict(getattr(tool, "input_schema", None) or {}),
            "annotations": getattr(tool, "annotations", None),
        }
        for tool in listed.tools
    ]


async def _call_tool(source: Any, tool: str, arguments: dict[str, Any]) -> Any:
    async with _client(source) as client:
        result = await client.call_tool(tool, arguments)
    text = "\n".join(
        str(getattr(part, "text", "")) for part in result.content or [] if hasattr(part, "text")
    )
    if result.is_error:
        raise LiveCallFailed(text[:300] or f"{tool} returned an error", outcome="refused")
    if result.structured_content is not None:
        structured = result.structured_content
        if isinstance(structured, dict) and set(structured) == {"result"}:
            return structured["result"]
        return structured
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return text


def _run(coroutine: Any, timeout: float) -> Any:
    async def bounded() -> Any:
        return await asyncio.wait_for(coroutine, timeout=max(0.05, timeout))

    try:
        return asyncio.run(bounded())
    except TimeoutError as exc:
        raise LiveCallFailed(f"no answer within {timeout:g}s", outcome="timeout") from exc
    except LiveCallFailed:
        raise
    except BaseExceptionGroup as group:
        first = group.exceptions[0] if group.exceptions else group
        if isinstance(first, LiveCallFailed):
            raise first from group
        raise LiveCallFailed(_reason(first), outcome="unreachable") from group
    except Exception as exc:
        raise LiveCallFailed(_reason(exc), outcome="unreachable") from exc


def _reason(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text.splitlines()[0][:300]


def api_search(source: Any, query: str, timeout: float) -> Any:
    from pheasant.federation import acl as live_acl

    endpoint = check_endpoint(endpoint_of(source))
    url = endpoint.replace("{query}", quote(query))
    headers = (
        live_acl.resolve_delegated_headers(source)
        if getattr(settings_of(source), "auth_mode", "shared") == "delegated"
        else headers_of(source)
    )
    request = Request(url, headers={"Accept": "application/json", **headers})
    try:
        with urlopen(request, timeout=max(0.05, timeout)) as response:
            return json.loads(response.read().decode("utf-8"))
    except TimeoutError as exc:
        raise LiveCallFailed(f"no answer within {timeout:g}s", outcome="timeout") from exc
    except Exception as exc:
        outcome = "refused" if getattr(exc, "code", None) in {401, 403} else "unreachable"
        raise LiveCallFailed(_reason(exc), outcome=outcome) from exc
