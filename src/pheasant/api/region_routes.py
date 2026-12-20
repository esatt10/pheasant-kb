from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from pheasant.services import region_status


def register_region_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/region/status",
        description="What is still waking or warming after the region scaled up, if anything.",
    )
    def region_status_route() -> dict:
        return region_status.region_status(services)
