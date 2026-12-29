from __future__ import annotations

from dataclasses import asdict, fields
from typing import Any

from pheasant.config.wiki import WikiSettings
from pheasant.persistence import workspace_scope
from pheasant.security.authorization import allowed, require_permission
from pheasant.services import ServiceContext, audit, setting_scopes
from pheasant.services.errors import InvalidRequest
from pheasant.services.private_visibility import require_open

SECTION = "wiki"
CHANGEABLE = tuple(item.name for item in fields(WikiSettings) if item.name != "interval_seconds")
SECURITY = "security.manage"


def _defaults(context: ServiceContext) -> dict[str, Any]:
    return asdict(context.config.wiki)


def _overlay(
    context: ServiceContext, knowledge_base: str | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    return setting_scopes.read(context, SECTION, CHANGEABLE, knowledge_base)


def _whole(context: ServiceContext) -> dict[str, Any]:
    return setting_scopes.of_workspace(context, SECTION, CHANGEABLE)


def current(context: ServiceContext, knowledge_base: str | None = None) -> WikiSettings:
    overlay, _meta = _overlay(context, knowledge_base)
    held = {**_defaults(context), **overlay}
    whole = _whole(context).get("enabled", context.config.wiki.enabled)
    held["enabled"] = bool(held["enabled"]) and bool(whole)
    return WikiSettings(**held)


def on(context: ServiceContext, knowledge_base: str | None = None) -> bool:
    return current(context, knowledge_base).enabled


def describe(context: ServiceContext, knowledge_base: str | None = None) -> dict[str, Any]:
    overlay, meta = _overlay(context, knowledge_base)
    return {
        "settings": asdict(current(context, knowledge_base)),
        "defaults": _defaults(context),
        "changed": sorted(overlay),
        "workspace_enabled": bool(_whole(context).get("enabled", context.config.wiki.enabled)),
        **meta,
    }


def _may(context: ServiceContext, names: set[str], kb_id: str, scope: str | None) -> None:
    from pheasant.services.private_visibility import owns_private_kb

    mine = names <= {"enabled"} and scope != setting_scopes.WORKSPACE
    if mine and not allowed(SECURITY) and owns_private_kb(context, kb_id):
        return
    require_permission(SECURITY)


def _coerce(name: str, value: Any) -> Any:
    kind = type(getattr(WikiSettings(), name))
    if kind is bool:
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in {"true", "on", "yes", "1"}:
            return True
        if text in {"false", "off", "no", "0"}:
            return False
        raise InvalidRequest(f"wiki.{name} must be true or false; got {value!r}")
    if kind is str:
        return str(value)
    if isinstance(value, bool):
        raise InvalidRequest(f"wiki.{name} must be a number; got {value!r}")
    try:
        return kind(value)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(f"wiki.{name} must be a number; got {value!r}") from exc


def update(
    context: ServiceContext,
    changes: dict[str, Any],
    actor: str | None,
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    changes, scope = setting_scopes.split_scope(changes)
    if not isinstance(changes, dict) or not changes:
        raise InvalidRequest("name at least one wiki setting to change")
    kb_id = context.knowledge_base(knowledge_base)
    if scope != setting_scopes.WORKSPACE:
        require_open(context, kb_id)
    _may(context, set(changes), kb_id, scope)
    unknown = sorted(set(changes) - set(CHANGEABLE))
    if unknown:
        raise InvalidRequest(
            f"unknown wiki setting(s): {', '.join(unknown)}; known: {', '.join(CHANGEABLE)}"
        )
    where = setting_scopes.target(
        context, SECTION, CHANGEABLE, _defaults(context), knowledge_base, scope, changes
    )
    coerced = {
        name: None if value is None else _coerce(name, value) for name, value in changes.items()
    }
    data = setting_scopes.apply(where, coerced)
    if where.override and coerced.get("enabled") is not None:
        data["enabled"] = coerced["enabled"]
    try:
        WikiSettings(**{**_defaults(context), **where.inherited, **data})
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(str(exc)) from exc
    setting_scopes.store(context, where, SECTION, data, actor)
    audit.record(
        context.state,
        "wiki.settings",
        "wiki",
        kb_id if where.override else workspace_scope.settings_key(context.config.knowledge_base_id),
        knowledge_base=kb_id,
        details={"changes": coerced},
        actor=actor,
    )
    from pheasant.services import wiki_upkeep

    wiki_upkeep.hide_where_off(context)
    return describe(context, knowledge_base)
