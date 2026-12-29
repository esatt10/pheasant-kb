from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest, SettingLocked

SECTION = "agent_session"
WORKSPACE, KNOWLEDGE_BASE, SESSION, LOCK, BUILT_IN = (
    "workspace",
    "knowledge_base",
    "session",
    "lock",
    "built_in",
)
AUTO, ON, OFF = "auto", "on", "off"
LOCKS = "locked"


@dataclass(frozen=True)
class Setting:
    name: str
    label: str
    says: str
    default: str = AUTO
    choices: tuple[str, ...] = ()
    lockable: bool = True


SETTINGS: dict[str, Setting] = {
    one.name: one
    for one in (
        Setting(
            "web",
            "Web search",
            "Whether the agent and answers may search the internet.",
            choices=(AUTO, ON, OFF),
        ),
        Setting("model", "Model", "The model that writes and plans."),
        Setting("decision_model", "Judging model", "The model that checks answers."),
        Setting(
            "reasoning",
            "Reasoning",
            "How long the model thinks before it writes.",
            choices=(AUTO, "low", "medium", "high"),
        ),
        Setting(
            "length",
            "Length",
            "How long answers are.",
            choices=(AUTO, "short", "medium", "long"),
        ),
        Setting(
            "artifacts",
            "Saved reports",
            "Whether answers use saved reports.",
            default="include",
            choices=("include", "exclude", "only"),
        ),
        Setting(
            "live",
            "Live sources",
            "Whether answers ask live sources.",
            choices=(AUTO, "include", "exclude", "only"),
        ),
        Setting("workflow", "Workflow", "How questions are answered."),
        Setting(
            "without_asking",
            "Changes without asking",
            "Which of your requests the agent does at once. Deleting, sending and spending "
            "always ask.",
            default="nothing",
            choices=("nothing", "changes"),
        ),
    )
}
FOR_THIS_SESSION = {
    "sources": "Which sources are asked.",
    "source_types": "Which kinds of source are asked.",
    "knowledge_bases": "Which knowledge bases are asked.",
    "path_prefix": "The folder or file that is asked.",
    "exclude_documents": "Documents that are left out.",
    "as_of": "The day that is asked about. The agent changes nothing while it is set.",
}
_LISTS = frozenset({"sources", "source_types", "knowledge_bases", "exclude_documents"})
_REQUEST = {
    "web": "web",
    "model": "model",
    "decision_model": "decision_model",
    "length": "depth",
    "artifacts": "artifacts",
    "live": "live",
    "workflow": "workflow",
}
_BY_ITSELF = frozenset({"gtm", "watches", "indexing", "internal", "schedules"})
_WEB = {AUTO: None, ON: "always", OFF: OFF}


def _coerce(name: str, value: Any) -> Any:
    if name in _LISTS:
        if not isinstance(value, (list, tuple)):
            raise InvalidRequest(f"{name} must be a list")
        return [str(one) for one in value][:200]
    said = str(value or "").strip()
    setting = SETTINGS.get(name)
    if setting is None:
        return said[:400]
    if name == "web" and isinstance(value, bool):
        return ON if value else OFF
    if setting.choices and said not in setting.choices:
        raise InvalidRequest(f"{name} must be one of {', '.join(setting.choices)}; got {said!r}")
    return said[:200]


def _checked(changes: Any, known: Any) -> dict[str, Any]:
    if not isinstance(changes, Mapping):
        raise InvalidRequest("settings must be an object")
    unknown = sorted(set(changes) - set(known))
    if unknown:
        raise InvalidRequest(
            f"unknown setting(s): {', '.join(unknown)}; known: {', '.join(sorted(known))}"
        )
    return {
        str(name): None if value in (None, "", []) else _coerce(str(name), value)
        for name, value in changes.items()
    }


def _saved(context: ServiceContext) -> dict[str, Any]:
    from pheasant.services import setting_scopes

    if getattr(context, "state", None) is None:
        return {}
    return setting_scopes.of_workspace(context, SECTION, {*SETTINGS, LOCKS})


def locks(context: ServiceContext) -> dict[str, Any]:
    saved = _saved(context)
    return {
        name: saved.get(name, SETTINGS[name].default)
        for name in saved.get(LOCKS) or ()
        if name in SETTINGS
    }


def _region(context: ServiceContext, name: str) -> tuple[Any, str] | None:
    from pheasant.services import models, web_research

    if name == "web":
        mode = web_research.current(context).mode
        return (OFF if mode == OFF else AUTO), KNOWLEDGE_BASE
    if name in ("model", "decision_model"):
        catalog = models.effective(context).config.models
        chosen = catalog.default_chat if name == "model" else catalog.default_decision
        return (chosen, WORKSPACE) if chosen else None
    return None


def effective(
    context: ServiceContext, session: Mapping[str, Any] | None = None
) -> dict[str, dict[str, Any]]:
    saved, held = _saved(context), dict(session or {})
    locked = set(saved.get(LOCKS) or ())
    found: dict[str, dict[str, Any]] = {}
    for name, setting in SETTINGS.items():
        value, origin = setting.default, BUILT_IN
        if name in saved:
            value, origin = saved[name], WORKSPACE
        elif (region := _region(context, name)) is not None:
            value, origin = region
        if name in locked:
            origin = LOCK
        elif held.get(name) is not None:
            value, origin = held[name], SESSION
        found[name] = {"value": value, "origin": origin, "locked": name in locked}
    for name in FOR_THIS_SESSION:
        if held.get(name):
            found[name] = {"value": held[name], "origin": SESSION, "locked": False}
    return found


def chosen(context: ServiceContext, session: Mapping[str, Any] | None = None) -> dict[str, Any]:
    saved = {name: one for name, one in _saved(context).items() if name in SETTINGS}
    held = locks(context)
    said = {name: one for name, one in (session or {}).items() if name not in held}
    return {**saved, **said, **held}


def value(context: ServiceContext, name: str, session: Mapping[str, Any] | None = None) -> Any:
    return effective(context, session)[name]["value"]


def refuse_locked(context: ServiceContext, changes: Mapping[str, Any]) -> None:
    held = locks(context)
    for name, wanted in changes.items():
        if name in held and wanted is not None and wanted != held[name]:
            raise SettingLocked(SETTINGS[name].label, str(held[name]))


def changed(context: ServiceContext, session: Mapping[str, Any], changes: Any) -> dict[str, Any]:
    checked = _checked(changes, {*SETTINGS, *FOR_THIS_SESSION})
    refuse_locked(context, checked)
    _usable(context, checked)
    kept = {**session, **checked}
    return {name: one for name, one in kept.items() if one is not None}


def _usable(context: ServiceContext, checked: Mapping[str, Any]) -> None:
    from pheasant.services import models

    if checked.get("model") or checked.get("decision_model"):
        config = models.effective(context).config
        models.resolve(config, checked.get("model"), checked.get("decision_model"))


def describe(context: ServiceContext, session: Mapping[str, Any] | None = None) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = effective(context, session)
    return {
        "settings": [
            {
                "name": name,
                "label": setting.label,
                "says": setting.says,
                "choices": list(setting.choices),
                "lockable": setting.lockable,
                **held[name],
            }
            for name, setting in SETTINGS.items()
        ],
        "session": {name: held[name]["value"] for name in FOR_THIS_SESSION if name in held},
        "changed": sorted(name for name, one in held.items() if one["origin"] == SESSION),
        "who_can_change": "An Admin can change what is locked, in Admin > Agents.",
    }


def update(
    context: ServiceContext, changes: Any, locked: list[str] | None, actor: str | None
) -> dict[str, Any]:
    from pheasant.services import audit, setting_scopes

    require_permission("security.manage")
    checked = _checked(changes or {}, SETTINGS)
    _usable(context, checked)
    if locked is not None:
        unknown = sorted({str(name) for name in locked} - set(SETTINGS))
        if unknown:
            raise InvalidRequest(f"cannot lock {', '.join(unknown)}")
        checked[LOCKS] = sorted(set(locked)) or None
    if not checked:
        raise InvalidRequest("name a setting to change or lock")
    defaults = {name: None for name in (*SETTINGS, LOCKS)}
    target = setting_scopes.target(context, SECTION, {*SETTINGS, LOCKS}, defaults)
    setting_scopes.store(context, target, SECTION, setting_scopes.apply(target, checked), actor)
    audit.record(
        context.state,
        "agents.session_settings",
        "agents",
        SECTION,
        details={"changes": checked},
        actor=actor,
    )
    return describe(context)


def _by_a_person(request: Any) -> bool:
    from pheasant.telemetry import usage

    channel = usage.current_channel() or getattr(request, "channel", None)
    return channel not in _BY_ITSELF


def _said(request: Any, name: str) -> Any:
    if name == "model" and not request.model and (routing := request.model_routing):
        mode, chosen = routing.get("mode"), routing.get("models") or []
        if mode in (None, OFF):
            return None
        return str(chosen[0]) if mode == "custom" and len(chosen) == 1 else AUTO
    if name == "reasoning":
        return (getattr(request, "options", None) or {}).get("reasoning_effort")
    given = getattr(request, _REQUEST[name], None)
    if name == "web" and given is not None:
        from pheasant.services import web_research

        mode = web_research.request_mode(given)
        return None if mode is None else OFF if mode == OFF else ON
    return None if given in (None, "", AUTO) else str(given)


def _keyword_web(context: ServiceContext, question: str) -> str | None:
    from pheasant.assistant import keywords

    settings = getattr(context.config, "assistant", None)
    if getattr(settings, "keywords", True) is False:
        return None
    directives = keywords.read(question or "")
    said = directives.web or getattr(directives, "web_switch", None)
    return None if not said or said == "status" else OFF if said == OFF else ON


def _of_its_session(context: ServiceContext, request: Any) -> dict[str, Any]:
    from pheasant.persistence import agent_records
    from pheasant.services import acting

    named = str(getattr(request, "conversation_id", None) or "").strip()
    if not named or getattr(context, "state", None) is None:
        return {}
    held = agent_records.session(context.state, named)
    if held is None or held["principal"] != acting.person(getattr(request, "principal", None)):
        return {}
    return dict(held["settings"] or {})


def _web(context: ServiceContext, kept: str) -> str | None:
    from pheasant.services import web_research
    from pheasant.services.errors import ServedQueryOnly

    if kept != AUTO:
        return _WEB[kept]
    try:
        return "fallback" if web_research.current(context).mode == OFF else None
    except ServedQueryOnly:
        return None


def hold(context: ServiceContext, request: Any) -> Any:
    if not _by_a_person(request):
        return request
    workspace, own = _saved(context), _of_its_session(context, request)
    if not workspace and not own:
        return request
    locked, given = locks(context), {}
    saved = {**workspace, **{name: one for name, one in own.items() if name not in locked}}
    names = [name for name in (*_REQUEST, "reasoning") if name in saved or name in locked]
    for name in names:
        said = _said(request, name)
        if name == "web" and said is None:
            said = _keyword_web(context, getattr(request, "question", "") or "")
        kept = saved.get(name, SETTINGS[name].default)
        if said is not None:
            if name in locked and said != kept:
                raise SettingLocked(SETTINGS[name].label, str(kept))
            continue
        if name == "web":
            kept = _web(context, kept)
        if kept in (None, AUTO):
            continue
        if name == "reasoning":
            given["options"] = {**(request.options or {}), "reasoning_effort": kept}
        else:
            given[_REQUEST[name]] = kept
    return replace(request, **given) if given else request


def request_values(settings: Mapping[str, Any]) -> dict[str, Any]:
    given: dict[str, Any] = {}
    for name, field in _REQUEST.items():
        kept = settings.get(name)
        if kept in (None, "", AUTO):
            continue
        given[field] = _WEB[kept] if name == "web" else kept
    if settings.get("reasoning") not in (None, "", AUTO):
        given["options"] = {"reasoning_effort": settings["reasoning"]}
    for name, field in (
        ("sources", "source_names"),
        ("source_types", "source_types"),
        ("knowledge_bases", "knowledge_bases"),
        ("path_prefix", "path_prefix"),
        ("exclude_documents", "exclude_documents"),
        ("as_of", "as_of"),
    ):
        if settings.get(name):
            given[field] = settings[name]
    return given


def web_is_off(context: ServiceContext) -> bool:
    return locks(context).get("web") == OFF
