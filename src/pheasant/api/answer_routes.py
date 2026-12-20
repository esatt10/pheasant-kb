"""Conflicts between cited sources, and answer reuse, over HTTP.

One router per plane. Each handler parses the request and calls one service:
`services.conflicts` (the disagreements answers found, and what a person
decided about each) and `services.answer_reuse` (the region's reuse switch,
and clearing what it kept). MCP's ``list_conflicts``, ``resolve_conflict``
and ``configure_answer_reuse`` call the same functions. The per-answer
switches are fields of ``POST /assistant/chat``: ``reuse`` and
``options.conflicts``.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.services import answer_reuse, conflicts
from pheasant.services.artifacts import owner


class ResolveBody(BaseModel):
    action: str
    side: str | None = None
    note: str | None = None
    knowledge_base: str | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None


def register_answer_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/conflicts",
        description="Transport adapter. The operation is `services.conflicts.list_conflicts`.",
    )
    def list_conflicts(
        status: str = "open",
        source_name: str | None = None,
        path_prefix: str | None = None,
        limit: int = 50,
        offset: int = 0,
        knowledge_base: str | None = None,
        principal: str | None = None,
    ) -> dict:
        """Transport adapter. The operation is `services.conflicts.list_conflicts`."""

        return conflicts.list_conflicts(
            services,
            knowledge_base=knowledge_base,
            source_name=source_name,
            path_prefix=path_prefix,
            status=status,
            limit=limit,
            offset=offset,
            principal=principal,
        )

    @app.post(
        "/conflicts/{conflict_id}/resolve",
        description="Transport adapter. The operation is `services.conflicts.resolve`.",
    )
    def resolve_conflict(conflict_id: str, body: ResolveBody) -> dict:
        """Transport adapter. The operation is `services.conflicts.resolve`."""

        return conflicts.resolve(
            services,
            conflict_id,
            action=body.action,
            side=body.side,
            note=body.note,
            knowledge_base=body.knowledge_base,
            principal=body.principal,
            principal_groups=body.principal_groups,
        )

    @app.get(
        "/assistant/reuse/settings",
        description="Transport adapter. The operation is `services.answer_reuse.describe`.",
    )
    def get_answer_reuse(knowledge_base: str | None = None) -> dict:
        """Transport adapter. The operation is `services.answer_reuse.describe`."""

        return answer_reuse.describe(services, knowledge_base)

    @app.put(
        "/assistant/reuse/settings",
        description="Transport adapter. The operation is `services.answer_reuse.update`.",
    )
    def configure_answer_reuse(
        body: dict[str, Any], principal: str | None = None, knowledge_base: str | None = None
    ) -> dict:
        """Transport adapter. The operation is `services.answer_reuse.update`."""

        return answer_reuse.update(services, body, owner(principal), knowledge_base)

    @app.delete(
        "/assistant/reuse",
        description="Transport adapter. The operation is `services.answer_reuse.clear`.",
    )
    def clear_answer_reuse(knowledge_base: str | None = None) -> dict:
        """Transport adapter. The operation is `services.answer_reuse.clear`."""

        return answer_reuse.clear(services, knowledge_base)
