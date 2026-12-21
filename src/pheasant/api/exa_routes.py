from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.services import exa_usage, exa_websets


class WebsetPreviewBody(BaseModel):
    webset_id: str
    knowledge_base: str | None = None
    connection: str | None = None


class WebsetLinkBody(BaseModel):
    name: str
    webset_id: str
    knowledge_base: str | None = None
    connection: str | None = None
    table_name: str | None = None
    description: str | None = None


def register_exa_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/research/exa/calls",
        description="Transport adapter. The operation is `services.exa_usage.calls`.",
    )
    def list_exa_calls(
        knowledge_base: str | None = None,
        feature: str | None = None,
        workspace: str | None = None,
        days: int = 30,
        limit: int = 100,
        before: str | None = None,
    ) -> dict:
        return exa_usage.calls(
            services,
            knowledge_base=knowledge_base,
            workspace=workspace,
            feature=feature,
            days=days,
            limit=limit,
            before=before,
        )

    @app.get(
        "/research/exa/spend",
        description="Transport adapter. The operation is `services.exa_usage.spend`.",
    )
    def get_exa_spend(days: int = 30) -> dict:
        return exa_usage.spend(services, days=days)

    @app.post(
        "/sources/exa-websets/preview",
        description="Transport adapter. The operation is `services.exa_websets.preview`.",
    )
    def preview_exa_webset(body: WebsetPreviewBody) -> dict:
        return exa_websets.preview(
            services,
            body.webset_id,
            knowledge_base=body.knowledge_base,
            connection=body.connection,
        )

    @app.post(
        "/sources/exa-websets",
        description="Transport adapter. The operation is `services.exa_websets.link`.",
    )
    def link_exa_webset(body: WebsetLinkBody) -> dict:
        return exa_websets.link(
            services,
            name=body.name,
            webset_id=body.webset_id,
            knowledge_base=body.knowledge_base,
            connection=body.connection,
            table_name=body.table_name,
            description=body.description,
        )
