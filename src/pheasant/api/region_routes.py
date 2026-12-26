from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.services import region_status, upkeep


class RunBody(BaseModel):
    apply: bool = False
    preview_id: str | None = None


class RepairBody(BaseModel):
    repairs: list[str]
    choice: str


def register_region_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/region/status",
        description="What is still waking or warming after the region scaled up, if anything.",
    )
    def region_status_route() -> dict:
        return region_status.region_status(services)

    @app.get(
        "/region/upkeep",
        description="Upkeep's rules, held items, repairs and receipts "
        "(`services.upkeep.describe`).",
    )
    def describe_upkeep() -> dict:
        return upkeep.describe(services)

    @app.post(
        "/region/upkeep/run",
        description=(
            "Previews a tidy. With apply true and the preview's id it runs that list, and if "
            "the list has changed since it returns a new preview (`services.upkeep.run`)."
        ),
    )
    def run_upkeep(body: RunBody) -> dict:
        return upkeep.run(services, apply=body.apply, preview_id=body.preview_id)

    @app.post(
        "/region/upkeep/holds/{item_id}/restore",
        description="Puts a held item back; twice is the same as once (`services.upkeep.restore`).",
    )
    def restore_held(item_id: str) -> dict:
        return upkeep.restore(services, item_id)

    @app.delete(
        "/region/upkeep/holds/{item_id}",
        description="Removes a held item before its date (`services.upkeep.remove`).",
    )
    def remove_held(item_id: str) -> dict:
        return upkeep.remove(services, item_id)

    @app.post(
        "/region/upkeep/repairs",
        description="Try failing work again, or drop it (`services.upkeep.decide`).",
    )
    def decide_repairs(body: RepairBody) -> dict:
        return upkeep.decide(services, body.repairs, body.choice)
