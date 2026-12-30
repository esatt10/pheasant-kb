from __future__ import annotations

from dataclasses import replace
from typing import Any

from pheasant.config.media import (
    ONLINE,
    PAGE_VIDEOS,
    PAGES,
    PER_KB,
    RECORDINGS,
    SPEECH,
    SPONSORS,
    MediaSettings,
)
from pheasant.media import choices
from pheasant.media.choices import SECTION
from pheasant.persistence import workspace_scope
from pheasant.security.authorization import allowed, require_permission
from pheasant.services import ServiceContext, audit, setting_scopes
from pheasant.services.errors import InvalidRequest
from pheasant.services.private_visibility import require_open

SECURITY = "security.manage"
CHOICES = {
    "pages": PAGES,
    "recordings": RECORDINGS,
    "online_video": ONLINE,
    "page_videos": PAGE_VIDEOS,
    "sponsors": SPONSORS,
    "speech_service": SPEECH,
}


def current(context: ServiceContext, knowledge_base: str | None = None) -> MediaSettings:
    return choices.for_kb(context.config, context.state, context.knowledge_base(knowledge_base))


def connected(context: ServiceContext) -> dict[str, dict[str, Any]]:
    from pheasant.media import pictures as vectors
    from pheasant.media import speech, vision

    media = context.config.ingestion.media
    eyes = vision.from_config(context.config)
    return {
        "speech": {
            "service": "Microsoft MAI-Transcribe",
            "connected": speech.ready(media.speech),
            "does": "Turns sound into words. Sound files are sent to it.",
        },
        "speech_fallback": {
            "service": "ElevenLabs Scribe",
            "connected": speech.scribe_connected(media.speech),
            "does": "Turns sound into words when Microsoft's service can't.",
        },
        "vision": {
            "service": getattr(eyes, "model", None) or "a picture model",
            "connected": eyes is not None,
            "does": "Reads pages and pictures that have no text. The pictures are sent to it.",
        },
        "pictures": {
            "service": f"Voyage {media.pictures.model}",
            "connected": vectors.embedder(context.config) is not None,
            "does": "Finds pictures by what they show. The pictures are sent to it.",
        },
    }


def _defaults(context: ServiceContext) -> dict[str, Any]:
    media = context.config.ingestion.media
    return {name: getattr(media, name) for name in PER_KB}


def _overlay(
    context: ServiceContext, knowledge_base: str | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    return setting_scopes.read(context, SECTION, PER_KB, knowledge_base)


def describe(context: ServiceContext, knowledge_base: str | None = None) -> dict[str, Any]:
    overlay, meta = _overlay(context, knowledge_base)
    return {
        "settings": choices.as_dict(current(context, knowledge_base)),
        "defaults": choices.as_dict(context.config.ingestion.media),
        "changed": sorted(overlay),
        "choices": {name: list(held) for name, held in CHOICES.items()},
        "services": connected(context),
        **meta,
    }


def _coerce(name: str, value: Any) -> Any:
    if name in CHOICES:
        said = "off" if value is False else str(value).strip().lower()
        if said not in CHOICES[name]:
            raise InvalidRequest(
                f"media.{name} must be one of {', '.join(CHOICES[name])}; got {value!r}"
            )
        return said
    try:
        held = float(value)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(f"media.{name} must be a number; got {value!r}") from exc
    if isinstance(value, bool) or not 0 <= held <= 100_000:
        raise InvalidRequest(f"media.{name} must be between 0 and 100000; got {value!r}")
    return held


def _may(context: ServiceContext, kb_id: str, scope: str | None) -> None:
    from pheasant.services.private_visibility import owns_private_kb

    mine = scope != setting_scopes.WORKSPACE
    if mine and not allowed(SECURITY) and owns_private_kb(context, kb_id):
        return
    require_permission(SECURITY)


def update(
    context: ServiceContext,
    changes: dict[str, Any],
    actor: str | None,
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    changes, scope = setting_scopes.split_scope(changes)
    if not isinstance(changes, dict) or not changes:
        raise InvalidRequest("name at least one setting to change")
    kb_id = context.knowledge_base(knowledge_base)
    if scope != setting_scopes.WORKSPACE:
        require_open(context, kb_id)
    _may(context, kb_id, scope)
    unknown = sorted(set(changes) - set(PER_KB))
    if unknown:
        raise InvalidRequest(
            f"unknown media setting(s): {', '.join(unknown)}; known: {', '.join(PER_KB)}"
        )
    defaults = choices.as_dict(context.config.ingestion.media)
    where = setting_scopes.target(
        context, SECTION, PER_KB, defaults, knowledge_base, scope, changes
    )
    coerced = {
        name: None if value is None else _coerce(name, value) for name, value in changes.items()
    }
    data = setting_scopes.apply(where, coerced)
    replace(context.config.ingestion.media, **{**where.inherited, **data})
    setting_scopes.store(context, where, SECTION, data, actor)
    audit.record(
        context.state,
        "media.settings",
        "media",
        kb_id if where.override else workspace_scope.settings_key(context.config.knowledge_base_id),
        knowledge_base=kb_id,
        details={"changes": coerced},
        actor=actor,
    )
    if {"pages", "recordings"} & set(coerced):
        from pheasant.services import media_work

        media_work.read_again(context, kb_id)
    return describe(context, knowledge_base)
