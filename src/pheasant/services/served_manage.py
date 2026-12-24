from __future__ import annotations

from typing import Any

from pheasant.services import ServiceContext, served_grants, served_links
from pheasant.services.errors import InvalidRequest

ACTIONS = (
    "serve",
    "grants",
    "change_grant",
    "end_grant",
    "grant_requests",
    "served_settings",
    "leave_served",
)
_FIELDS = ("sources", "mode", "per_minute", "share", "ends_at", "person", "keep_words")
_SETTINGS = ("in_workspace_search", "keep_words")


def is_invitation(value: str | None) -> bool:
    return str(value or "").strip().startswith(served_grants.PREFIX)


def _only(given: dict[str, Any], allowed: tuple[str, ...]) -> dict[str, Any]:
    if unknown := sorted(set(given) - set(allowed)):
        raise InvalidRequest(f"unknown: {', '.join(unknown)}; use {', '.join(allowed)}")
    return given


def manage(
    context: ServiceContext, knowledge_base: str, action: str, given: dict[str, Any]
) -> dict[str, Any]:
    if action == "grants":
        return served_grants.listing(context, knowledge_base)
    if action == "grant_requests":
        return served_grants.requests(context)
    if action == "served_settings":
        return served_links.change(context, knowledge_base, **_only(given, _SETTINGS))
    if action == "leave_served":
        return served_links.leave(context, knowledge_base)
    given = dict(given)
    if action == "serve" and given.pop("preview", False):
        return served_grants.preview(context, knowledge_base)
    grant_id = str(given.pop("grant", "") or "")
    if action != "serve" and not grant_id:
        raise InvalidRequest("name the grant, from action grants")
    if action == "end_grant":
        return served_grants.end(context, knowledge_base, grant_id)
    fields = _only(given, _FIELDS)
    if isinstance(fields.get("sources"), list):
        fields["sources"] = tuple(str(name) for name in fields["sources"])
    request = served_grants.GrantRequest(**fields)
    if action == "serve":
        return served_grants.create(context, knowledge_base, request)
    return served_grants.change(context, knowledge_base, grant_id, request)
