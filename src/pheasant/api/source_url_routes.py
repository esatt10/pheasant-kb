from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel, Field

from pheasant.services import source_urls


class EditSourceUrlsRequest(BaseModel):
    add: list[str] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)
    sync_now: bool = True


def register_source_url_routes(app: FastAPI, *, services: Any) -> None:
    @app.post(
        "/sources/{source_name}/urls",
        description=(
            "Add URLs to a web collection or remove them, keeping every other page.\n"
            "\n"
            "``urls`` is the list afterwards; ``added``/``removed`` what changed, and\n"
            "``already_listed``/``not_listed`` what did not need to."
        ),
    )
    def edit_source_urls(source_name: str, req: EditSourceUrlsRequest) -> dict:
        return source_urls.edit_urls(
            services,
            source_urls.UrlEditRequest(
                source_name=source_name,
                add=list(req.add),
                remove=list(req.remove),
                sync=req.sync_now,
            ),
        )
