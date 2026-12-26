from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from pheasant.persistence import workspace_scope
from pheasant.services import push_capture
from pheasant.services.errors import SourceNotFound


def register_push_routes(app: FastAPI, *, services: Any) -> None:
    @app.get("/webhooks/sources/{source_name}")
    @app.post("/webhooks/sources/{source_name}")
    async def source_webhook(
        source_name: str,
        request: Request,
        validation_token: str | None = Query(default=None, alias="validationToken"),
    ):
        if validation_token is not None:
            return PlainTextResponse(validation_token, status_code=200)
        body = await request.body()
        if workspace_scope.is_company_caller() and not services.state.rows(
            "SELECT 1 AS one FROM sources WHERE name=?", (source_name,)
        ):
            raise HTTPException(status_code=404, detail=f"Unknown source: {source_name}")
        headers = dict(request.headers)
        provider = (
            "gdrive"
            if "x-goog-resource-state" in {k.lower() for k in headers}
            else "sharepoint"
            if "clientstate" in body.decode("utf-8", errors="ignore").lower()
            else "webhook"
        )
        try:
            return push_capture.capture(
                services, source_name, headers=headers, body=body, provider=provider
            )
        except SourceNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
