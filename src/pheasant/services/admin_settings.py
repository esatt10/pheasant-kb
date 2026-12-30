from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from pheasant.security.authorization import allowed, require_permission
from pheasant.services import ServiceContext, setting_catalog
from pheasant.services.errors import InvalidRequest
from pheasant.services.private_visibility import require_open
from pheasant.services.setting_catalog import OPERATOR, Item

SESSION = "agent_session"
KEEP = object()
_WHO = {
    OPERATOR: "The operator",
    setting_catalog.SECURITY: "An Admin",
    setting_catalog.SETTINGS_MANAGE: "An Admin or a Contributor",
}
OWN, WORKSPACE, BUILT_IN = "knowledge_base", "workspace", "built_in"


@dataclass(frozen=True)
class Held:
    values: dict[str, Any]
    defaults: dict[str, Any]
    here: frozenset[str] = frozenset()
    own: frozenset[str] = frozenset()


def _scoped(section: str, module: str) -> Callable[[ServiceContext], Held]:
    def read(context: ServiceContext) -> Held:
        from importlib import import_module

        held = import_module(f"pheasant.services.{module}")
        overlay, meta = held._overlay(context)
        defaults = held._defaults(context)
        base = defaults if isinstance(defaults, dict) else asdict(defaults)
        own = frozenset(meta.get("overrides") or ())
        return Held({**base, **overlay}, base, frozenset(overlay), own)

    return read


def _web_search(context: ServiceContext) -> Held:
    from pheasant.services import search_providers, web_research

    overlay, _meta = search_providers._overlay(context)
    base = asdict(web_research._defaults(context))
    return Held({**base, **overlay}, base, frozenset(overlay))


def _guard(context: ServiceContext) -> Held:
    from pheasant.security import content_guard as guard
    from pheasant.services import content_guard, setting_scopes

    overlay, meta = setting_scopes.read(context, content_guard.SECTION, guard.CHANGEABLE)
    now = content_guard.policy_for(context).as_dict()
    base = asdict(context.config.security.content_guard)
    own = frozenset(meta.get("overrides") or ())
    return Held(now, base, frozenset(overlay), own)


def _agents(context: ServiceContext) -> Held:
    from pheasant.persistence import run_store
    from pheasant.services import agent_settings

    saved = run_store.switch(context.state, context.config.knowledge_base_id).get("settings") or {}
    values = asdict(agent_settings.rules(context))
    return Held(values, asdict(context.config.agents), frozenset(saved))


def _controls(context: ServiceContext) -> Held:
    from pheasant.services import region_controls
    from pheasant.telemetry import answer_spend, spend

    config = context.config
    saved = spend.read_controls(config, context.state)
    answers = region_controls._answers(config, saved)
    values = {
        "monthly_spend_limit": spend.effective_limit(config, saved),
        "deep_answer_spend_limit": answer_spend.effective_limit(config, saved),
        "max_concurrent_deep_answers": answer_spend.effective_concurrency(config, saved),
        "max_concurrent_answers": answers["max_concurrent"],
    }
    defaults = {
        "monthly_spend_limit": spend.configured_limit(config),
        "deep_answer_spend_limit": answer_spend.configured_limit(config),
        "max_concurrent_deep_answers": answer_spend.configured_concurrency(config),
        "max_concurrent_answers": answers["default_max_concurrent"],
    }
    return Held(values, defaults, frozenset(name for name in values if saved.get(name) is not None))


def _models(context: ServiceContext) -> Held:
    from pheasant.services import models

    catalog, saved = context.config.models, models._saved_defaults(context.config, context.state)
    defaults = {"chat": catalog.default_chat, "decision": catalog.default_decision}
    return Held({**defaults, **saved}, defaults, frozenset(saved))


def _signing_in(context: ServiceContext) -> Held:
    from pheasant.services import offboarding

    entra = context.config.security.entra
    top = {
        "session_hours": int(entra.session_hours),
        "session_idle_minutes": int(getattr(entra, "session_idle_minutes", 0) or 0),
    }
    if not (entra.enabled and entra.tenant_id):
        return Held({}, {})
    now = offboarding.session_limits(context.state, context.config.knowledge_base_id, entra)
    values = {"session_hours": now["hours"], "session_idle_minutes": now["idle_minutes"]}
    return Held(values, top, frozenset(name for name in top if values[name] != top[name]))


def _cadence(context: ServiceContext) -> Held:
    from pheasant.sync.pipeline import default_interval

    key = "default_source_interval_seconds"
    configured = getattr(context.config.sync.scheduler, key, None)
    now = default_interval(context.config, context.state)
    return Held(
        {key: now}, {key: configured}, frozenset({key} if now != (configured or None) else ())
    )


READ: dict[str, Callable[[ServiceContext], Held]] = {
    "web_research": _scoped("web_research", "web_research"),
    "web_search": _web_search,
    "answer_reuse": _scoped("answer_reuse", "answer_reuse"),
    "artifacts": _scoped("artifacts", "artifact_settings"),
    "live_sources": _scoped("live_sources", "live_sources"),
    "wiki": _scoped("wiki", "wiki_settings"),
    "media": _scoped("media", "media_settings"),
    "content_guard": _guard,
    "agents": _agents,
    "region_controls": _controls,
    "model_defaults": _models,
    "session_policy": _signing_in,
    "sync_schedule": _cadence,
}


def _write(context: ServiceContext, item: Item, value: Any, actor: str | None) -> None:
    from pheasant.services import (
        agent_settings,
        answer_reuse,
        artifact_settings,
        content_guard,
        live_sources,
        media_settings,
        models,
        offboarding,
        region_controls,
        search_providers,
        sync_pipelines,
        web_research,
        wiki_settings,
    )

    change = {item.key: value}
    if item.section == "session_policy":
        top = _signing_in(context).defaults
        offboarding.set_sessions(
            context, **{item.key: int(top[item.key] if value is None else value)}
        )
        return
    if item.section == "sync_schedule":
        top = _cadence(context).defaults[item.key]
        sync_pipelines.set_defaults(context, top if value is None else value, actor)
        return
    {
        "web_research": lambda: web_research.update(context, change, actor),
        "web_search": lambda: search_providers.update(context, change, actor),
        "answer_reuse": lambda: answer_reuse.update(context, change, actor),
        "artifacts": lambda: artifact_settings.update(context, change, actor),
        "live_sources": lambda: live_sources.update_settings(context, change, actor),
        "wiki": lambda: wiki_settings.update(context, change, actor),
        "media": lambda: media_settings.update(context, change, actor),
        "content_guard": lambda: content_guard.update_policy(context, change, actor),
        "agents": lambda: agent_settings.update(context, change, actor),
        "region_controls": lambda: region_controls.update(context, change),
        "model_defaults": lambda: models.set_defaults(context, change),
    }[item.section]()


def _may(context: ServiceContext, item: Item) -> bool:
    if item.who == OPERATOR:
        from pheasant.services import region_controls

        return allowed(setting_catalog.SECURITY) and region_controls._is_operator(context)
    return allowed(item.who)


def _labels(context: ServiceContext, name: str) -> dict[str, str]:
    catalog = context.config.models
    if name in ("model_defaults.chat", f"{SESSION}.model"):
        return {str(one.id): one.label or str(one.id) for one in catalog.chat}
    if name in ("model_defaults.decision", f"{SESSION}.decision_model"):
        return {str(one.id): one.label or str(one.id) for one in catalog.decisions}
    if name == f"{SESSION}.workflow":
        from pheasant.assistant.workflows import list_workflows

        return {str(one["name"]): str(one["name"]) for one in list_workflows()}
    return {}


def _choices(item: Item, labels: dict[str, str]) -> list[str]:
    if item.name == "content_guard.disabled":
        from pheasant.security import content_guard

        return [one.name for one in content_guard.DETECTORS]
    if item.name == "artifacts.retention_kinds":
        return ["files", "report", "thread", "draft", "question"]
    return list(item.choices) or list(labels)


def _shown(context: ServiceContext, item: Item, held: Held) -> dict[str, Any]:
    from pheasant.services import setting_scopes

    page = next(page for page in setting_catalog.PAGES if page.id == item.page)
    origin = OWN if item.key in held.own else WORKSPACE if item.key in held.here else BUILT_IN
    per_kb = item.key in setting_scopes.section(item.section).per_kb
    labels = _labels(context, item.name)
    return {
        "name": item.name,
        "label": item.label,
        "says": item.says,
        "area": page.area,
        "page": item.page,
        "kind": item.kind,
        "choices": _choices(item, labels),
        "labels": labels,
        "unit": item.unit,
        "value": held.values.get(item.key),
        "default": held.defaults.get(item.key),
        "origin": origin,
        "changed": origin != BUILT_IN,
        "per_knowledge_base": per_kb,
        "can_change": _may(context, item),
        "who": _WHO[item.who],
        "warns": item.warns,
    }


def _sessions(context: ServiceContext) -> list[dict[str, Any]]:
    from pheasant.services import session_settings

    told = session_settings.describe(context)["settings"]
    labels = {one["name"]: _labels(context, f"{SESSION}.{one['name']}") for one in told}
    return [
        {
            "name": f"{SESSION}.{one['name']}",
            "label": one["label"],
            "says": one["says"],
            "area": setting_catalog.AGENTS,
            "page": "sessions",
            "kind": setting_catalog.CHOICE,
            "choices": one["choices"] or ["auto", *labels[one["name"]]],
            "labels": labels[one["name"]],
            "unit": "",
            "value": one["value"],
            "default": session_settings.SETTINGS[one["name"]].default,
            "origin": one["origin"],
            "changed": one["origin"] == WORKSPACE or one["locked"],
            "locked": one["locked"],
            "lockable": True,
            "per_knowledge_base": False,
            "can_change": allowed(setting_catalog.SECURITY),
            "who": "An Admin",
            "warns": "",
        }
        for one in told
        if one["name"] in session_settings.SETTINGS
    ]


def _matches(words: list[str], shown: dict[str, Any], more: str) -> bool:
    text = f"{shown['name']} {shown['label']} {shown['says']} {shown['page']} {more}".lower()
    text = text.replace("_", " ")
    return all(word in text for word in words)


_SESSION_WORDS = {
    "web": "internet online browse",
    "model": "llm gpt claude ai",
    "without_asking": "approval permission automatic",
    "length": "short long detail",
    "reasoning": "think effort",
    "artifacts": "report",
}


def everything(context: ServiceContext, query: str = "") -> list[dict[str, Any]]:
    words = str(query or "").lower().replace("_", " ").split()
    found = [
        one
        for one in _sessions(context)
        if _matches(words, one, _SESSION_WORDS.get(one["name"].rpartition(".")[2], ""))
    ]
    held: dict[str, Held] = {}
    for item in setting_catalog.ITEMS:
        if item.section not in held:
            held[item.section] = READ[item.section](context)
        if item.section == "session_policy" and not held[item.section].values:
            continue
        shown = _shown(context, item, held[item.section])
        if item.section == "model_defaults" and not shown["choices"]:
            continue
        if _matches(words, shown, item.words):
            found.append(shown)
    return found


def _paused(context: ServiceContext) -> bool:
    from pheasant.persistence import run_store

    return bool(run_store.switch(context.state, context.config.knowledge_base_id).get("paused"))


def describe(context: ServiceContext, query: str = "") -> dict[str, Any]:
    require_permission(setting_catalog.SETTINGS_MANAGE)
    require_open(context, context.knowledge_base())
    return {
        "knowledge_base": context.knowledge_base(),
        "agents_paused": _paused(context),
        "areas": [
            {
                "id": area,
                "label": label,
                "says": says,
                "pages": [
                    {"id": page.id, "label": page.label}
                    for page in setting_catalog.pages_of(area)
                    if allowed(page.needs)
                ],
            }
            for area, label, says in setting_catalog.AREAS
        ],
        "settings": everything(context, query),
    }


def change(
    context: ServiceContext,
    name: str,
    value: Any = KEEP,
    locked: bool | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    require_permission(setting_catalog.SETTINGS_MANAGE)
    section, _, key = str(name or "").partition(".")
    if section == SESSION:
        from pheasant.services import session_settings

        if key not in session_settings.SETTINGS:
            raise InvalidRequest(f"There is no setting {name}.")
        locks = None
        if locked is not None:
            held = set(session_settings.locks(context))
            locks = sorted(held | {key} if locked else held - {key})
        changes = {} if value is KEEP else {key: value}
        session_settings.update(context, changes, locks, actor)
        return next(one for one in _sessions(context) if one["name"] == name)
    item = next((one for one in setting_catalog.ITEMS if one.name == name), None)
    if item is None:
        near = [one["name"] for one in everything(context, key or section)][:5]
        hint = f" Did you mean {', '.join(near)}?" if near else ""
        raise InvalidRequest(f"There is no setting {name}.{hint}")
    if value is KEEP:
        raise InvalidRequest("Send a value, or null to reset it.")
    if locked is not None:
        raise InvalidRequest(f"{item.label} cannot be locked. Only session defaults can.")
    if item.who == OPERATOR and not _may(context, item):
        from pheasant.services.errors import OperatorRequired

        raise OperatorRequired(f"change “{item.label}”")
    require_permission(setting_catalog.SECURITY if item.who == OPERATOR else item.who)
    _write(context, item, value, actor)
    return _shown(context, item, READ[item.section](context))
