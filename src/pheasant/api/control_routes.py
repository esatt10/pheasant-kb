from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from pheasant.services import region_controls
from pheasant.telemetry.spend import SpendLimitReached


def register_control_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/region/controls",
        description=(
            "The kill switch, this month's model spend against its limit, the\n"
            "deep-research limits and the answer limit (Admin; the amounts are an\n"
            "operator admin's)."
        ),
    )
    def get_region_controls() -> dict:
        return region_controls.describe(services)

    @app.put(
        "/region/controls",
        description=(
            "Suspend or restore access, or set the spend limits (operator admin):\n"
            "``suspended``, ``reason``, ``monthly_spend_limit``,\n"
            "``deep_answer_spend_limit``, ``max_concurrent_deep_answers`` and\n"
            "``max_concurrent_answers`` (``null`` for the deployment's default)."
        ),
    )
    def set_region_controls(body: dict[str, Any]) -> dict:
        return region_controls.update(services, body)

    @app.exception_handler(SpendLimitReached)
    async def spend_limit(_request: Any, exc: SpendLimitReached) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content={"detail": str(exc), "code": exc.code, "retryable": exc.retryable},
        )
