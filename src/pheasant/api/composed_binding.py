from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import unquote

from starlette.concurrency import run_in_threadpool

from pheasant.services import composed_storage, fluid_cut, kb_scope
from pheasant.services.errors import ReadOnlyComposition

WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_STORED = re.compile(
    r"^/(?:api/)?(?:artifacts(?:/.*)?|documents/(?:archive|reinstate|archived)|sources/upload"
    r"|assistant/attachments|visibility/wait"
    r"|ingest/(?:submit|status|acknowledge|reconcile))/?$"
)
_CONFIRM = re.compile(r"^/(?:api/)?assistant/attachments/confirm/?$")
_SOURCE = re.compile(r"^/(?:api/)?(?:sources|sync/pipelines|sync)/([^/]+)")


def _own_source(path: str) -> str | None:
    found = _SOURCE.match(path)
    name = unquote(found.group(1)) if found else ""
    return name if "~" in name else None


def may_write(path: str) -> bool:
    return bool(_STORED.match(path) or _CONFIRM.match(path) or _own_source(path))


class ComposedStorageBinding:
    def __init__(self, app: Any, *, services: Any) -> None:
        self.app = app
        self.services = services

    def _place(self, name: str, path: str, writing: bool) -> str | None:
        if not fluid_cut.is_virtual(self.services, name):
            return None
        if _STORED.match(path):
            return composed_storage.locate(self.services, name, writing=writing)
        held = composed_storage.locate(self.services, name, writing=False)
        source = _own_source(path) or ""
        if kb_scope.owner_of(source, self.services.config.knowledge_base_id) == held:
            return held
        if writing:
            raise ReadOnlyComposition(name)
        return None

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        name = kb_scope.requested()
        path = str(scope.get("path") or "")
        if (
            scope.get("type") != "http"
            or not name
            or not (_STORED.match(path) or _own_source(path))
        ):
            await self.app(scope, receive, send)
            return
        writing = str(scope.get("method") or "GET").upper() in WRITES
        try:
            place = await run_in_threadpool(self._place, name, path, writing)
        except ValueError as error:
            await _refuse(send, error)
            return
        if place is None:
            await self.app(scope, receive, send)
            return
        with kb_scope.bound_storage(place, name):
            await self.app(scope, receive, send)


async def _refuse(send: Any, error: Exception) -> None:
    body = json.dumps(
        {
            "detail": str(error),
            "code": getattr(error, "code", "INVALID_REQUEST"),
            "retryable": bool(getattr(error, "retryable", False)),
        }
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": int(getattr(error, "status", 400)),
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def install_composed_storage_binding(app: Any, *, services: Any) -> None:
    app.add_middleware(ComposedStorageBinding, services=services)
