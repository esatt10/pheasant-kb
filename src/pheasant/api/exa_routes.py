from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from pheasant.services import exa_usage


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
