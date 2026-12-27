from __future__ import annotations

import json
import re
from typing import Any

from pheasant.api import offload
from pheasant.persistence import workspace_scope
from pheasant.services import kb_scope
from pheasant.services import workspaces as workspace_service
from pheasant.services.errors import WorkspaceDirectoryUnavailable

HEADER = "x-pheasant-workspace"
PRINCIPAL_HEADER = "x-pheasant-principal"
_INTERNAL = re.compile(r"^/(?:api/)?internal(?:/|$)")


def _header(scope: dict, name: str) -> str | None:
    wanted = name.encode()
    for key, value in scope.get("headers") or []:
        if key.lower() == wanted:
            return value.decode("latin-1").strip()
    return None


class WorkspaceBinding:
    def __init__(self, app: Any, *, services: Any) -> None:
        self.app = app
        self.services = services

    def _resolve(self) -> tuple[Any, str | None, bool, Any]:
        workspace, override = workspace_service.for_request(self.services, kb_scope.requested())
        return (
            workspace,
            override,
            workspace_service.is_company_caller(self.services),
            workspace_service.tenant_of(self.services, workspace),
        )

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        kb_override: str | None = None
        company_caller = False
        principal: str | None
        if _INTERNAL.match(path):
            named = _header(scope, HEADER)
            workspace = named if named is not None else workspace_scope.ALL
            principal = _header(scope, PRINCIPAL_HEADER)
            try:
                tenant = await offload.lookup(workspace_service.tenant_of, self.services, workspace)
            except (WorkspaceDirectoryUnavailable, offload.LookupTimedOut):
                await self._refuse(scope, send, WorkspaceDirectoryUnavailable())
                return
        else:
            from pheasant.security.identity import current_identity

            identity = current_identity()
            principal = (identity.principal or "") if identity is not None else ""
            try:
                if workspace_scope.REGION.enforced:
                    workspace, kb_override, company_caller, tenant = await offload.lookup(
                        self._resolve
                    )
                else:
                    workspace, kb_override, company_caller, tenant = self._resolve()
            except (WorkspaceDirectoryUnavailable, offload.LookupTimedOut):
                await self._refuse(scope, send, WorkspaceDirectoryUnavailable())
                return
            except Exception as error:
                if getattr(error, "code", "") != "UNKNOWN_KNOWLEDGE_BASE":
                    raise
                from pheasant.api import a2a_routes

                if a2a_routes.named_agent(path) is not None:
                    await self._refuse(scope, send, error, a2a_routes.refused_body())
                    return
                await self._refuse(scope, send, error)
                return
        kb = kb_scope.requested() or kb_override
        tokens = workspace_scope.set_scope(workspace, kb)
        asked = workspace_scope.bind_request(workspace, company_caller=company_caller)
        tenant_token = workspace_scope.bind_tenant(tenant)
        kb_token = kb_scope.bind(kb_override) if kb_override else None
        principal_token = workspace_scope.bind_principal(principal)
        try:
            await self.app(scope, receive, send)
        finally:
            workspace_scope.reset_principal(principal_token)
            workspace_scope.reset_request(asked)
            if kb_token is not None:
                kb_scope.unbind(kb_token)
            workspace_scope.reset_tenant(tenant_token)
            workspace_scope.reset_scope(tokens)

    @staticmethod
    async def _refuse(
        scope: dict, send: Any, error: Exception, shaped: bytes | None = None
    ) -> None:
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 4404})
            return
        body = (
            shaped
            or json.dumps(
                {
                    "detail": str(error),
                    "code": getattr(error, "code", "INVALID_REQUEST"),
                    "retryable": bool(getattr(error, "retryable", False)),
                }
            ).encode()
        )
        await send(
            {
                "type": "http.response.start",
                "status": int(getattr(error, "status", 404)),
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def install_workspace_binding(app: Any, *, services: Any) -> None:
    app.add_middleware(WorkspaceBinding, services=services)
