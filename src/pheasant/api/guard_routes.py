"""The sensitive content guard over HTTP.

One router per plane. Each handler parses the request and calls one function
of `services.content_guard`; MCP's ``set_guard_policy``,
``list_sensitive_findings``, ``resolve_finding`` and
``scan_for_sensitive_content`` call the same ones. The knowledge base is the
``knowledge_base`` parameter or the request's binding (``/k/<kb>/``).
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.services import content_guard
from pheasant.services.artifacts import owner


class ResolveFindingBody(BaseModel):
    source_name: str
    path: str
    action: str
    note: str | None = None
    knowledge_base: str | None = None
    principal: str | None = None


class ScanBody(BaseModel):
    source_name: str | None = None
    offset: int = 0
    limit: int = content_guard.SCAN_BATCH
    knowledge_base: str | None = None


def register_guard_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/guard/policy",
        description=(
            "Transport adapter. The operation is `services.content_guard.describe_policy`."
        ),
    )
    def get_guard_policy(knowledge_base: str | None = None) -> dict:
        """Transport adapter. The operation is `services.content_guard.describe_policy`."""

        return content_guard.describe_policy(services, knowledge_base)

    @app.put(
        "/guard/policy",
        description="Transport adapter. The operation is `services.content_guard.update_policy`.",
    )
    def set_guard_policy(
        body: dict[str, Any], principal: str | None = None, knowledge_base: str | None = None
    ) -> dict:
        """Transport adapter. The operation is `services.content_guard.update_policy`."""

        return content_guard.update_policy(services, body, owner(principal), knowledge_base)

    @app.get(
        "/guard/findings",
        description="Transport adapter. The operation is `services.content_guard.list_findings`.",
    )
    def list_sensitive_findings(
        source_name: str | None = None,
        category: str | None = None,
        severity: str | None = None,
        status: str = "open",
        exception: bool | None = None,
        limit: int = 50,
        offset: int = 0,
        knowledge_base: str | None = None,
    ) -> dict:
        """Transport adapter. The operation is `services.content_guard.list_findings`."""

        return content_guard.list_findings(
            services,
            knowledge_base=knowledge_base,
            source_name=source_name,
            category=category,
            severity=severity,
            status=status,
            exception=exception,
            limit=limit,
            offset=offset,
        )

    @app.post(
        "/guard/findings/resolve",
        description="Transport adapter. The operation is `services.content_guard.resolve`.",
    )
    def resolve_finding(body: ResolveFindingBody) -> dict:
        """Transport adapter. The operation is `services.content_guard.resolve`."""

        return content_guard.resolve(
            services,
            source_name=body.source_name,
            relative_path=body.path,
            action=body.action,
            knowledge_base=body.knowledge_base,
            note=body.note,
            actor=owner(body.principal),
        )

    @app.post(
        "/guard/scan",
        description="Transport adapter. The operation is `services.content_guard.scan_indexed`.",
    )
    def scan_for_sensitive_content(body: ScanBody) -> dict:
        """Transport adapter. The operation is `services.content_guard.scan_indexed`."""

        return content_guard.scan_indexed(
            services,
            knowledge_base=body.knowledge_base,
            source_name=body.source_name,
            offset=body.offset,
            limit=body.limit,
        )
