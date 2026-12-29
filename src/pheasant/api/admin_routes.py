from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.services import acting, admin_needs, admin_settings


class ChangeBody(BaseModel):
    name: str
    value: Any = None
    locked: bool | None = None


def register_admin_routes(app: FastAPI, services: Any) -> None:
    @app.get(
        "/admin/settings",
        description="Every setting with its value, where that comes from and its default, by "
        "area. q finds one by its name or by common words.",
    )
    def list_admin_settings(q: str = "") -> dict:
        return admin_settings.describe(services, q)

    @app.put(
        "/admin/settings",
        description="Change one setting by its name. A value of null resets it. locked holds a "
        "session default for everyone.",
    )
    def change_admin_setting(body: ChangeBody) -> dict:
        given = {"value": body.value} if "value" in body.model_fields_set else {}
        return admin_settings.change(
            services, body.name, locked=body.locked, actor=acting.person(None), **given
        )

    @app.get("/admin/needs", description="What waits for an Admin here, most urgent first.")
    def list_admin_needs() -> dict:
        return admin_needs.needs(services)
