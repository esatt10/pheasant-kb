"""Which settings are the workspace's and which a knowledge base sets for itself.

HTTP only, said here as rule 13 asks: the Admin page draws its scope selector
from it. An agent needs no catalog: every settings tool already answers with
its own ``scope`` and ``overrides``, and refuses a workspace-wide key sent for
one knowledge base with the reason.
"""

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
        """Transport adapter. The operation is `services.setting_scopes.catalog`."""

        require_permission("knowledge.use")
        return setting_scopes.catalog(services, knowledge_base)
