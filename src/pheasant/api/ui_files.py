from __future__ import annotations

import mimetypes
from typing import Any

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.routing import Match, Mount
from starlette.staticfiles import StaticFiles

PUBLIC_UI_FILES = frozenset(
    {
        "/",
        "/index.html",
        "/pheasant.png",
        "/pheasant-96.png",
        "/favicon-48.png",
        "/apple-touch-icon.png",
        "/icon-192.png",
        "/icon-512.png",
        "/icon-maskable-512.png",
        "/manifest.webmanifest",
    }
)

mimetypes.add_type("application/manifest+json", ".webmanifest")


class UiFiles(StaticFiles):
    def __init__(self, *, app: FastAPI, directory: str) -> None:
        super().__init__(directory=directory, html=True)
        self._routes = app.router.routes

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1000, "reason": ""})
            return
        if scope["type"] == "http" and scope["method"] not in {"GET", "HEAD"}:
            allowed = self._methods(scope)
            if allowed:
                raise HTTPException(
                    status_code=405,
                    detail="Method Not Allowed",
                    headers={"Allow": ", ".join(allowed)},
                )
            raise HTTPException(
                status_code=404,
                detail=f"This region has no {scope['method']} {scope['path']}.",
            )
        await super().__call__(scope, receive, send)

    def _methods(self, scope: Any) -> list[str]:
        found: set[str] = set()
        for route in self._routes:
            if isinstance(route, Mount):
                continue
            if route.matches(scope)[0] is Match.PARTIAL:
                found |= set(getattr(route, "methods", None) or ())
        return sorted(found)
