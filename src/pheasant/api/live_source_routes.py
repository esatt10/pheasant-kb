"""Live sources over HTTP: register, look, try, keep, switch.

One router per plane, as `api/app.py`'s ceiling comment asks. Each handler
parses the request and calls `services.live_sources`; MCP's ``live_sources``
tool calls the same functions. Searching one needs no route of its own:
``POST /search``, ``/search/batch`` and ``/assistant/chat`` take ``live`` and a
leading ``@<key>``.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel, Field

from pheasant.services import live_sources


class RegisterLiveSourceRequest(BaseModel):
    name: str
    #: An MCP server's URL (streamable HTTP), or an HTTP search API's.
    endpoint: str
    #: The @key; derived from the name when absent.
    key: str | None = None
    #: A stored connection whose token is sent to the endpoint.
    connection: str | None = None
    description: str | None = None
    #: adapter, mode (live | keep_cited | sync_selected), search_tool, max_results ...
    live: dict[str, Any] = Field(default_factory=dict)
    #: List the server's tools first, so a source that cannot search is refused.
    probe: bool = True


class TestLiveSourceRequest(BaseModel):
    query: str | None = None


class KeepItemRequest(BaseModel):
    item_id: str


def register_live_source_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/live-sources",
        description="Every live source, the region's switch and each source's last day of calls.",
    )
    def list_live_sources() -> dict:
        """Every live source, the region's switch and each source's last day of calls."""

        return live_sources.list_all(services)

    @app.post("/live-sources", description="Register a live source and make its @key.")
    def register_live_source(req: RegisterLiveSourceRequest) -> dict:
        """Register a live source and make its @key."""

        return live_sources.register(
            services,
            name=req.name,
            endpoint=req.endpoint,
            key=req.key,
            connection=req.connection,
            description=req.description,
            live=dict(req.live),
            probe=req.probe,
        )

    @app.get(
        "/live-sources/settings",
        description="Whether live sources are asked, by default, and their limits.",
    )
    def live_search_settings(knowledge_base: str | None = None) -> dict:
        """Whether live sources are asked, by default, and their limits."""

        return live_sources.describe_settings(services, knowledge_base)

    @app.put(
        "/live-sources/settings",
        description=(
            "Turn live sources on or off, or change the default and limits, for every replica."
        ),
    )
    def update_live_search_settings(
        changes: dict[str, Any], knowledge_base: str | None = None
    ) -> dict:
        """Turn live sources on or off, or change the default and limits, for every replica."""

        return live_sources.update_settings(services, changes, None, knowledge_base)

    @app.get(
        "/live-sources/{name}",
        description="One live source: how it is reached, what was kept, its recent calls.",
    )
    def describe_live_source(name: str) -> dict:
        """One live source: how it is reached, what was kept, its recent calls."""

        return live_sources.describe(services, name)

    @app.post(
        "/live-sources/{name}/test",
        description="The tools pheasant may call on it and, with a query, one search of it.",
    )
    def test_live_source(name: str, req: TestLiveSourceRequest) -> dict:
        """The tools pheasant may call on it and, with a query, one search of it."""

        return live_sources.test(services, name, req.query)

    @app.post(
        "/live-sources/{name}/keep",
        description="Read one result whole and index it as a document of the source.",
    )
    def keep_live_item(name: str, req: KeepItemRequest) -> dict:
        """Read one result whole and index it as a document of the source."""

        return live_sources.keep_item(services, name, req.item_id)

    @app.post(
        "/live-sources/{name}/forget",
        description="Stop keeping one result; the next sync removes its document.",
    )
    def forget_live_item(name: str, req: KeepItemRequest) -> dict:
        """Stop keeping one result; the next sync removes its document."""

        return live_sources.forget_item(services, name, req.item_id)
