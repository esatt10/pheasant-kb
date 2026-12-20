from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel, Field

from pheasant.services import live_sources


class RegisterLiveSourceRequest(BaseModel):
    name: str
    endpoint: str
    key: str | None = None
    connection: str | None = None
    description: str | None = None
    live: dict[str, Any] = Field(default_factory=dict)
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
        return live_sources.list_all(services)

    @app.post("/live-sources", description="Register a live source and make its @key.")
    def register_live_source(req: RegisterLiveSourceRequest) -> dict:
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
        return live_sources.update_settings(services, changes, None, knowledge_base)

    @app.get(
        "/live-sources/{name}",
        description="One live source: how it is reached, what was kept, its recent calls.",
    )
    def describe_live_source(name: str) -> dict:
        return live_sources.describe(services, name)

    @app.post(
        "/live-sources/{name}/test",
        description="The tools pheasant may call on it and, with a query, one search of it.",
    )
    def test_live_source(name: str, req: TestLiveSourceRequest) -> dict:
        return live_sources.test(services, name, req.query)

    @app.post(
        "/live-sources/{name}/keep",
        description="Read one result whole and index it as a document of the source.",
    )
    def keep_live_item(name: str, req: KeepItemRequest) -> dict:
        return live_sources.keep_item(services, name, req.item_id)

    @app.post(
        "/live-sources/{name}/forget",
        description="Stop keeping one result; the next sync removes its document.",
    )
    def forget_live_item(name: str, req: KeepItemRequest) -> dict:
        return live_sources.forget_item(services, name, req.item_id)
