"""The region's telemetry over HTTP: ``GET /telemetry``, ``POST /telemetry/test``.

One router per plane. Each handler calls `services.telemetry_status`, which MCP
``get_telemetry_status`` / ``test_telemetry_destination`` use too, and which the
Admin page's Telemetry tab renders.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.services import telemetry_status


class TelemetryTestBody(BaseModel):
    destination: str


def register_telemetry_status_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/telemetry",
        description=(
            "Where the region's traces, logs and metrics go (Application Insights\n"
            "through Container Apps' managed agent included), what it records, the\n"
            "signal names and KQL to find them, and each extension's telemetry\n"
            "(Admin; the collector addresses are an operator admin's)."
        ),
    )
    def get_telemetry(window_hours: float = 24) -> dict:
        """Where the region's traces, logs and metrics go (Application Insights
        through Container Apps' managed agent included), what it records, the
        signal names and KQL to find them, and each extension's telemetry
        (Admin; the collector addresses are an operator admin's)."""

        return telemetry_status.describe(services, window_hours)

    @app.post(
        "/telemetry/test",
        description=(
            "Send one test span to ``prometheus``, ``stdout``, ``otlp`` or\n"
            "``azure_monitor`` and say what happened (operator admin)."
        ),
    )
    def test_telemetry(body: TelemetryTestBody) -> dict:
        """Send one test span to ``prometheus``, ``stdout``, ``otlp`` or
        ``azure_monitor`` and say what happened (operator admin)."""

        return telemetry_status.test(services, body.destination)
