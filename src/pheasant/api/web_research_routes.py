from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from pheasant.services import search_providers, web_research
from pheasant.services.artifacts import owner


def register_web_research_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/research/settings",
        description="Transport adapter. The operation is `services.web_research.describe`.",
    )
    def get_web_research(knowledge_base: str | None = None) -> dict:
        return web_research.describe(services, knowledge_base)

    @app.put(
        "/research/settings",
        description="Transport adapter. The operation is `services.web_research.update`.",
    )
    def configure_web_research(
        body: dict[str, Any], principal: str | None = None, knowledge_base: str | None = None
    ) -> dict:
        return web_research.update(services, body, owner(principal), knowledge_base)

    @app.get(
        "/research/workspace",
        description="Transport adapter. The operation is `services.search_providers.describe`.",
    )
    def get_web_search() -> dict:
        return search_providers.describe(services)

    @app.put(
        "/research/workspace",
        description="Transport adapter. The operation is `services.search_providers.update`.",
    )
    def configure_web_search(body: dict[str, Any], principal: str | None = None) -> dict:
        return search_providers.update(services, body, owner(principal))
