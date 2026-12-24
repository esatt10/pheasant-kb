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
    r"^/(?:api/)?(?:artifacts(?:/.*)?|drafts(?:/.*)?|documents/(?:archive|reinstate|archived)|sources/upload"
    r"|assistant/attachments|visibility/wait"
    r"|ingest/(?:submit|status|acknowledge|reconcile))/?$"
)
_CREATES = re.compile(
    r"^/(?:api/)?(?:sources(?:/(?:quick-add|exa-websets(?:/preview)?))?|sync|captures)/?$"
)
_PIPELINES = re.compile(r"^/(?:api/)?sync/pipelines/?$")
_CONFIRM = re.compile(r"^/(?:api/)?assistant/attachments/confirm/?$")
_SOURCE = re.compile(r"^/(?:api/)?(?:sources|sync/pipelines|sync)/([^/]+)")


def _own_source(path: str) -> str | None:
    found = _SOURCE.match(path)
    name = unquote(found.group(1)) if found else ""
    return name if "~" in name else None


def _extension(path: str) -> bool:
    from pheasant.extensions import extension_owned_prefixes

    return path.removeprefix("/api").startswith(extension_owned_prefixes())


def _stored(path: str, method: str) -> bool:
    if method == "POST" and _CREATES.match(path):
        return True
    if method == "GET" and _PIPELINES.match(path):
        return True
    return bool(_STORED.match(path)) or _extension(path)


def may_write(path: str, method: str = "POST") -> bool:
    return bool(_stored(path, method) or _CONFIRM.match(path) or _own_source(path))


def sync_own(services: Any, mode: str, start: Any) -> dict[str, Any] | None:
    names = composed_storage.own_sources(services)
    if names is None:
        return None
    started = [start(name, mode) for name in names]
    return {
        "status": started[0]["status"] if started else "nothing_to_sync",
        "job_id": next((row["job_id"] for row in started if row["job_id"]), None),
        "queued_tasks": [task for row in started for task in row["queued_tasks"]],
        "sources": names,
    }


class ComposedStorageBinding:
    def __init__(self, app: Any, *, services: Any) -> None:
        self.app = app
        self.services = services

    def _place(self, name: str, path: str, method: str) -> str | None:
        if not fluid_cut.is_virtual(self.services, name):
            return None
        writing = method in WRITES
        if _stored(path, method):
            writing = writing and not path.rstrip("/").endswith("/preview")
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
        method = str(scope.get("method") or "GET").upper()
        if (
            scope.get("type") != "http"
            or not name
            or not (_stored(path, method) or _own_source(path))
        ):
            await self.app(scope, receive, send)
            return
        try:
            place = await run_in_threadpool(self._place, name, path, method)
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
