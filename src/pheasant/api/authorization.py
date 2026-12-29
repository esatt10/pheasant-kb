from __future__ import annotations

from functools import wraps
from typing import Any

from fastapi.routing import APIRoute
from starlette.responses import JSONResponse

from pheasant.extensions import extension_permissions
from pheasant.security.authorization import PermissionDenied, require_permission
from pheasant.security.identity import current_identity
from pheasant.security.operations import require_operator_reach
from pheasant.security.permissions import HTTP_PERMISSIONS


def install_authorization(app: Any) -> None:
    permissions = extension_permissions("http", HTTP_PERMISSIONS)

    async def denied(_request, exc):
        return JSONResponse({"detail": str(exc), **exc.as_dict()}, status_code=403)

    app.add_exception_handler(PermissionDenied, denied)
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        original = route.app
        path = route.path

        def protect(handler, template):
            @wraps(handler)
            async def guarded(scope, receive, send):
                anyone = current_identity() is None and scope.get("state", {}).get("open_door")
                if anyone:
                    await handler(scope, receive, send)
                    return
                if not template.startswith(("/internal/", "/auth/")) and template != "/mcp":
                    permission = permissions.get((scope["method"], template), "unclassified")
                    try:
                        require_permission(permission)
                        require_operator_reach("http", (scope["method"], template))
                    except PermissionDenied as exc:
                        await JSONResponse({"detail": str(exc), **exc.as_dict()}, status_code=403)(
                            scope, receive, send
                        )
                        return
                await handler(scope, receive, send)

            return guarded

        route.app = protect(original, path)
