from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from pheasant.security.authorization import require_permission
from pheasant.services import setting_scopes


def register_setting_scope_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/settings/scopes",
        description="Transport adapter. The operation is `services.setting_scopes.catalog`.",
    )
    def list_setting_scopes(knowledge_base: str | None = None) -> dict:
        require_permission("knowledge.use")
        return setting_scopes.catalog(services, knowledge_base)
