from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import AsyncIterator
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from pheasant.a2a import legacy, signing
from pheasant.a2a import protocol as p
from pheasant.api import a2a_stream
from pheasant.api.agent_routes import register_agent_routes
from pheasant.api.mcp_connect import base_url, request_origin
from pheasant.persistence import a2a_store as store
from pheasant.security.authorization import PermissionDenied
from pheasant.services import a2a_publish, a2a_tasks
from pheasant.services.errors import ServiceError

logger = logging.getLogger(__name__)

MAX_BODY = 1_000_000
_CARD = re.compile(r"^/a2a/[^/]+/\.well-known/agent-card\.json$")
_AGENT = re.compile(r"^/a2a/([^/]+)(?:/|$)")
STREAM_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def is_public_card(request: Request) -> bool:
    return (
        request.method in ("GET", "HEAD")
        and bool(_CARD.match(request.url.path))
        and not request.headers.get("authorization")
    )


def named_agent(path: str) -> str | None:
    found = _AGENT.match(path)
    return found.group(1) if found else None


def refused_body() -> bytes:
    error = p.AgentNotFound("no agent answers at this address")
    return json.dumps(p.rest_error(error)).encode("utf-8")


def _as_a2a(exc: Exception) -> p.A2AError:
    if isinstance(exc, p.A2AError):
        return exc
    if isinstance(exc, PermissionDenied):
        return p.CallerNotPermitted(str(exc))
    if isinstance(exc, ServiceError):
        if exc.status == 404:
            return p.AgentNotFound("no agent answers at this address")
        if exc.status == 429:
            return p.TooManyTasks(str(exc))
        if exc.status < 500:
            return p.UnsupportedOperation(str(exc))
    logger.exception("an A2A request failed", exc_info=exc)
    return p.InternalError("the request could not be completed")


def _version(request: Request) -> str:
    return p.version_of(
        request.headers.get(p.VERSION_HEADER) or request.query_params.get("A2A-Version")
    )


async def _json(request: Request) -> Any:
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise p.BadRequest(f"a request is at most {MAX_BODY} bytes")
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise p.ParseError("the body is not JSON") from exc


class Adapter:
    def __init__(self, app: FastAPI, services: Any) -> None:
        self.app = app
        self.services = services

    def base(self, request: Request) -> str:
        config = self.services.config
        named = config.server.a2a.public_url
        if named:
            return str(named).rstrip("/")
        identity = getattr(self.app.state, "identity", None)
        public = identity.public_url("") if identity is not None else ""
        origin = request_origin(request.headers, request.url.scheme, request.url.netloc)
        return base_url(config, public, origin)

    def enforcing(self) -> bool:
        return bool(getattr(getattr(self.app.state, "identity", None), "enforcing", False))

    async def card(self, request: Request, endpoint: str) -> Response:
        version = p.V1
        try:
            if request.headers.get(p.VERSION_HEADER):
                version = _version(request)
        except p.A2AError as exc:
            return self._rest_error(exc)
        known = getattr(request.state, "identity", None) is not None
        secured = self.enforcing()
        found = await run_in_threadpool(
            a2a_publish.card,
            self.services,
            endpoint,
            self.base(request),
            public=secured and not known,
            secured=secured,
        )
        if found is None:
            return self._rest_error(p.AgentNotFound("no agent answers at this address"))
        shown = found if version == p.V1 else legacy.card_out(found)
        tag = '"' + hashlib.sha256(signing.canonical(shown)).hexdigest()[:32] + '"'
        age = int(self.services.config.server.a2a.card_max_age_seconds)
        scope = "private" if known else "public"
        headers = {
            "ETag": tag,
            "Cache-Control": f"{scope}, max-age={age}",
            "Vary": "Host, Authorization, A2A-Version",
        }
        if request.headers.get("if-none-match") == tag:
            return Response(status_code=304, headers=headers)
        return JSONResponse(shown, headers=headers)

    async def call(
        self, request: Request, endpoint: str, operation: str, params: dict[str, Any], binding: str
    ) -> Any:
        services = self.services
        if operation in (p.SEND, p.STREAM):
            message = p.incoming(params)
            identity = getattr(request.state, "identity", None)
            client = getattr(identity, "client_name", "") or request.headers.get("user-agent") or ""
            with a2a_tasks.arriving():
                run = await run_in_threadpool(
                    a2a_tasks.send, services, endpoint, message, binding=binding, client=client
                )
            if operation == p.STREAM:
                first = run.events[0][0] if run.events else 0
                return a2a_stream.events(services, run.task["id"], run=run, after=first - 1)
            task = run.task if message.immediately else await a2a_stream.settled(services, run)
            return {"task": p.trimmed(task, message.history_length)}
        if operation == p.GET_TASK:
            length = p.history_length(params.get("historyLength"))
            return await run_in_threadpool(
                a2a_tasks.get, services, endpoint, params.get("id"), length
            )
        if operation == p.LIST_TASKS:
            return await run_in_threadpool(a2a_tasks.listing, services, endpoint, params)
        if operation == p.CANCEL:
            return await run_in_threadpool(a2a_tasks.cancel, services, endpoint, params.get("id"))
        if operation == p.SUBSCRIBE:
            return await self._subscribe(endpoint, params.get("id"))
        if operation == p.EXTENDED_CARD:
            await run_in_threadpool(a2a_tasks.require_agent, services, endpoint)
            found = await run_in_threadpool(
                a2a_publish.card,
                services,
                endpoint,
                self.base(request),
                public=False,
                secured=self.enforcing(),
            )
            if found is None:
                raise p.AgentNotFound("no agent answers at this address")
            return found
        return await run_in_threadpool(a2a_tasks.push, services, endpoint, operation, params)

    async def _subscribe(self, endpoint: str, task_id: Any) -> AsyncIterator[dict[str, Any] | None]:
        def current() -> tuple[dict[str, Any], int, Any]:
            a2a_tasks.require_agent(self.services, endpoint)
            seq = store.next_seq(self.services.state, str(task_id or "")) - 1
            row = a2a_tasks.owned(self.services, endpoint, task_id)
            return row, seq, a2a_tasks.running(row["task_id"])

        row, seq, run = await run_in_threadpool(current)
        if row["state"] in p.TERMINAL:
            raise p.UnsupportedOperation("this task has already ended", taskId=row["task_id"])

        async def follow() -> AsyncIterator[dict[str, Any] | None]:
            yield {"task": row["task"]}
            if row["state"] in p.INTERRUPTED:
                return
            async for event in a2a_stream.events(self.services, row["task_id"], run=run, after=seq):
                yield event

        return follow()

    async def rpc(self, request: Request, endpoint: str) -> Response:
        request_id: Any = None
        try:
            body = await _json(request)
            if not isinstance(body, dict):
                raise p.BadRequest("send one JSON-RPC request")
            request_id = body.get("id")
            if request_id is not None and (
                isinstance(request_id, bool) or not isinstance(request_id, (str, int, float))
            ):
                request_id = None
                raise p.BadRequest("id is a string or a number")
            if body.get("jsonrpc") != "2.0" or not isinstance(body.get("method"), str):
                raise p.BadRequest("a request names jsonrpc 2.0 and a method")
            version = _version(request)
            method = body["method"]
            operation = method if version == p.V1 else p.METHODS_03.get(method)
            if operation not in p.OPERATIONS:
                raise p.MethodNotFound(
                    f"no method {method[:80]} in A2A {version}", method=method[:80]
                )
            params = body.get("params")
            if params is None:
                params = {}
            if not isinstance(params, dict):
                raise p.InvalidParams("params is an object", field="params")
            old = version == p.V03
            if old:
                params = legacy.params_in(operation, params)
            result = await self.call(request, endpoint, operation, params, p.JSONRPC)
        except Exception as exc:  # noqa: BLE001 - every failure is a JSON-RPC error
            return JSONResponse(p.rpc_error(_as_a2a(exc), request_id))

        def envelope(value: Any) -> dict[str, Any]:
            shown = legacy.result_out(operation, value) if old else value
            return {"jsonrpc": "2.0", "id": request_id, "result": shown}

        if operation in p.STREAMING:
            return StreamingResponse(
                a2a_stream.frames(result, envelope),
                media_type="text/event-stream",
                headers=STREAM_HEADERS,
            )
        if old and operation == p.SEND:
            return JSONResponse(
                {"jsonrpc": "2.0", "id": request_id, "result": legacy.task_out(result["task"])}
            )
        if old and operation == p.PUSH_DELETE:
            result = None
            return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": None})
        return JSONResponse(envelope(result))

    @staticmethod
    def _rest_error(error: p.A2AError) -> Response:
        return JSONResponse(p.rest_error(error), status_code=error.http, media_type=p.REST_MEDIA)

    async def rest(self, request: Request, endpoint: str, operation: str, **path: str) -> Response:
        try:
            old = _version(request) == p.V03
            params: dict[str, Any] = {}
            if request.method == "POST":
                body = await _json(request)
                if not isinstance(body, dict):
                    raise p.BadRequest("the body is a JSON object")
                if old and operation in (p.SEND, p.STREAM, p.PUSH_CREATE):
                    body = legacy.params_in(operation, body)
                params.update(body)
            else:
                params.update(request.query_params)
            params.update(path)
            result = await self.call(request, endpoint, operation, params, p.REST)
        except Exception as exc:  # noqa: BLE001 - every failure has the protocol's own shape
            return self._rest_error(_as_a2a(exc))

        def shown(value: Any) -> Any:
            return legacy.result_out(operation, value, rest=True) if old else value

        if operation in p.STREAMING:
            return StreamingResponse(
                a2a_stream.frames(result, shown),
                media_type="text/event-stream",
                headers=STREAM_HEADERS,
            )
        return JSONResponse(shown(result), media_type=p.REST_MEDIA)


REST_ROUTES: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("POST", "/message:send", p.SEND, ()),
    ("POST", "/message:stream", p.STREAM, ()),
    ("POST", "/tasks/{task_id}:cancel", p.CANCEL, ("id",)),
    ("POST", "/tasks/{task_id}:subscribe", p.SUBSCRIBE, ("id",)),
    ("GET", "/tasks/{task_id}:subscribe", p.SUBSCRIBE, ("id",)),
    ("GET", "/tasks", p.LIST_TASKS, ()),
    ("GET", "/tasks/{task_id}", p.GET_TASK, ("id",)),
    ("POST", "/tasks/{task_id}/pushNotificationConfigs", p.PUSH_CREATE, ("taskId",)),
    ("GET", "/tasks/{task_id}/pushNotificationConfigs", p.PUSH_LIST, ("taskId",)),
    (
        "GET",
        "/tasks/{task_id}/pushNotificationConfigs/{config_id}",
        p.PUSH_GET,
        ("taskId", "id"),
    ),
    (
        "DELETE",
        "/tasks/{task_id}/pushNotificationConfigs/{config_id}",
        p.PUSH_DELETE,
        ("taskId", "id"),
    ),
    ("GET", "/extendedAgentCard", p.EXTENDED_CARD, ()),
    ("GET", "/card", p.EXTENDED_CARD, ()),
)


def _rest_route(app: FastAPI, adapter: Adapter, route: tuple[str, str, str, tuple]) -> None:
    method, path, operation, names = route

    async def handle(request: Request) -> Response:
        given = request.path_params
        values = [given.get("task_id"), given.get("config_id")]
        found = dict(zip(names, values, strict=False))
        return await adapter.rest(request, given["agent"], operation, **found)

    app.add_api_route(
        f"/a2a/{{agent}}/v1{path}",
        handle,
        methods=[method],
        response_model=None,
        name=f"a2a_{operation}_{method.lower()}_{len(path)}",
        description=f"A2A {operation} over HTTP+JSON (`services.a2a_tasks`).",
    )


def register_a2a_routes(app: FastAPI, *, services: Any, remove_source: Any) -> None:
    adapter = Adapter(app, services)
    register_agent_routes(app, services=services, remove_source=remove_source, base_of=adapter.base)
    app.state.scheduler_upkeep = [
        *getattr(app.state, "scheduler_upkeep", []),
        lambda: a2a_tasks.beat(services),
    ]

    @app.get(
        "/.well-known/agent-card.json",
        response_model=None,
        description="The workspace's A2A card: its published knowledge bases as skills.",
    )
    async def workspace_card(request: Request) -> Response:
        return await adapter.card(request, a2a_publish.WORKSPACE)

    @app.get(
        a2a_publish.JWKS_PATH,
        response_model=None,
        description="The public key this region signs its A2A cards with.",
    )
    def card_keys() -> dict:
        return a2a_publish.jwks(services)

    @app.get(
        "/a2a/{agent}/.well-known/agent-card.json",
        response_model=None,
        description="A published knowledge base's A2A card (`services.a2a_publish.card`).",
    )
    async def agent_card(agent: str, request: Request) -> Response:
        return await adapter.card(request, agent)

    @app.post(
        "/a2a/{agent}",
        response_model=None,
        description="A2A over JSON-RPC, 1.0 and 0.3 (`services.a2a_tasks`).",
    )
    async def json_rpc(agent: str, request: Request) -> Response:
        return await adapter.rpc(request, agent)

    for route in REST_ROUTES:
        _rest_route(app, adapter, route)
