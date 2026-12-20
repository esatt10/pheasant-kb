"""Web research's region switch over HTTP: `services.web_research`, one adapter each.

The per-answer switch is the ``web`` field of ``POST /assistant/chat`` and its
stream (`api.assistant_routes`); these two routes are the region's default,
the same operations MCP ``configure_web_research`` and ``@web on|off|status``
call.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from pheasant.services import web_research
from pheasant.services.artifacts import owner


def register_web_research_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/research/settings",
        description="Transport adapter. The operation is `services.web_research.describe`.",
    )
    def get_web_research(knowledge_base: str | None = None) -> dict:
        """Transport adapter. The operation is `services.web_research.describe`."""

        return web_research.describe(services, knowledge_base)

    @app.put(
        "/research/settings",
        description="Transport adapter. The operation is `services.web_research.update`.",
    )
    def configure_web_research(
        body: dict[str, Any], principal: str | None = None, knowledge_base: str | None = None
    ) -> dict:
        """Transport adapter. The operation is `services.web_research.update`."""

        return web_research.update(services, body, owner(principal), knowledge_base)
