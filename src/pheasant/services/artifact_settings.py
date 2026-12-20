from __future__ import annotations

import json
from dataclasses import asdict, fields
from typing import Any

from pheasant.config.schema import ARTIFACT_KINDS, ArtifactsSettings
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest

SECTION = "artifacts"
_TYPES = {f.name: f.type for f in fields(ArtifactsSettings) if f.name != "learning"}


def _defaults(context: ServiceContext) -> dict[str, Any]:
    configured = getattr(context.config, "artifacts", None) or ArtifactsSettings()
    return {k: v for k, v in asdict(configured).items() if k in _TYPES}


def _overlay(
    context: ServiceContext, knowledge_base: str | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    from pheasant.services import setting_scopes

    return setting_scopes.read(context, SECTION, _TYPES, knowledge_base)


def current(context: ServiceContext, knowledge_base: str | None = None) -> ArtifactsSettings:
    overlay, _meta = _overlay(context, knowledge_base)
    return ArtifactsSettings(**{**_defaults(context), **overlay})


def describe(context: ServiceContext, knowledge_base: str | None = None) -> dict[str, Any]:
    overlay, meta = _overlay(context, knowledge_base)
    return {
        "settings": asdict(current(context, knowledge_base)),
        "defaults": _defaults(context),
        "changed": sorted(overlay),
        **meta,
    }


def _coerce(name: str, value: Any) -> Any:
    kind = str(_TYPES[name])
    if kind == "bool":
        if isinstance(value, bool):
            return value
        if str(value).strip().lower() in {"true", "on", "1", "yes"}:
            return True
        if str(value).strip().lower() in {"false", "off", "0", "no"}:
            return False
        raise InvalidRequest(f"artifacts.{name} must be true or false; got {value!r}")
    if kind == "int":
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise InvalidRequest(f"artifacts.{name} must be a whole number; got {value!r}") from exc
        if number < 0:
            raise InvalidRequest(f"artifacts.{name} cannot be negative")
        return number
    kinds = [str(k).strip().lower() for k in (value or [])]
    unknown = sorted(set(kinds) - set(ARTIFACT_KINDS))
    if isinstance(value, str) or unknown:
        raise InvalidRequest(
            f"artifacts.{name} is a list of {', '.join(ARTIFACT_KINDS)}; got {value!r}"
        )
    return kinds


def update(
    context: ServiceContext,
    changes: dict[str, Any],
    actor: str | None,
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    require_permission("artifacts.manage")
    from pheasant.services import setting_scopes

    changes, scope = setting_scopes.split_scope(changes)
    if not isinstance(changes, dict) or not changes:
        raise InvalidRequest("name at least one artifacts setting to change")
    unknown = sorted(set(changes) - set(_TYPES))
    if unknown:
        raise InvalidRequest(
            f"unknown artifacts setting(s): {', '.join(unknown)}; known: {', '.join(_TYPES)}"
        )
    where = setting_scopes.target(
        context, SECTION, _TYPES, _defaults(context), knowledge_base, scope, changes
    )
    coerced = {
        name: (None if value is None else _coerce(name, value)) for name, value in changes.items()
    }
    overlay = setting_scopes.apply(where, coerced)
    setting_scopes.store(context, where, SECTION, overlay, actor)
    if {"index_interval_seconds", "yield_to_content"} & set(changes):
        from pheasant.services import artifacts

        artifacts.apply_pacing(context)
    if "taxonomy_enabled" in changes:
        apply_taxonomy(context)
    return describe(context, knowledge_base)


def apply_taxonomy(context: ServiceContext) -> None:
    from pheasant.config.schema import SourceConfig
    from pheasant.registry.source_registry import SourceRegistry

    registry = SourceRegistry(context.config, context.state)
    configured = {source.name: source for source in context.config.sources}
    for row in context.state.rows(
        "SELECT config_json FROM sources WHERE type IN ('artifact','memory') OR id='artifacts'"
    ):
        payload = json.loads(row["config_json"])
        source = configured.get(payload["name"]) or SourceConfig.model_validate(payload)
        source.taxonomy.enabled = current(context).taxonomy_enabled
        registry.register_source(source, revive=False)
