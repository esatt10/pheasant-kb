from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, fields, replace
from typing import Any

from pheasant.config.assistant_web import EXA_FEATURES, AssistantWebSettings
from pheasant.persistence import workspace_scope
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest, ServiceError

SECTION = "web_search"
CHANGEABLE = ("exa_connection", "exa_workspace_monthly_cap_dollars", "exa_features")


class ExaNotConnected(ServiceError):
    status = 409
    code = "EXA_NOT_CONNECTED"

    def __init__(self, name: str) -> None:
        super().__init__(
            "Exa is not connected in this workspace: an Admin adds the key under "
            f"Sources > Connections > Exa (connection '{name}')"
        )
        self.name = name


@contextmanager
def _bound(context: ServiceContext, knowledge_base: str | None) -> Iterator[None]:
    if workspace_scope.bound() is not None:
        yield
        return
    from pheasant.services.workspaces import workspace_of_kb

    kb_id = context.knowledge_base(knowledge_base) if knowledge_base else None
    with workspace_scope.bind(workspace_of_kb(context, kb_id)):
        yield


def _overlay(context: ServiceContext) -> tuple[dict[str, Any], dict[str, Any]]:
    from pheasant.services import setting_scopes

    return setting_scopes.read(context, SECTION, CHANGEABLE)


def workspace_settings(
    context: ServiceContext, knowledge_base: str | None = None
) -> AssistantWebSettings:
    from pheasant.services import web_research

    with _bound(context, knowledge_base):
        base = web_research.current(context, knowledge_base)
        overlay, _meta = _overlay(context)
    try:
        return replace(base, **overlay)
    except (TypeError, ValueError):
        return base


def _connection(context: ServiceContext, name: str) -> dict[str, Any]:
    from pheasant.connections import resolve, vault

    state = getattr(context, "state", None)
    row = None
    if state is not None:
        try:
            row = vault.get_exact(state, name, workspace_scope.workspace())
        except Exception:
            row = None
    usable = row is not None and row.provider == "exa"
    check = (row.check or {}) if usable and row is not None else {}
    connected = usable and resolve.exact_secret(name, workspace_scope.workspace()) is not None
    return {
        "name": name,
        "connected": bool(connected),
        "checked": check.get("checked_at"),
        "detail": check.get("detail") or ("" if usable else "not connected"),
    }


def describe(context: ServiceContext) -> dict[str, Any]:
    require_permission("security.manage")
    with _bound(context, None):
        overlay, meta = _overlay(context)
        settings = workspace_settings(context)
        connection = _connection(context, settings.exa_connection)
    defaults = AssistantWebSettings()
    return {
        "settings": {name: getattr(settings, name) for name in CHANGEABLE},
        "defaults": {name: getattr(defaults, name) for name in CHANGEABLE},
        "changed": sorted(overlay),
        "changeable": list(CHANGEABLE),
        "features": list(EXA_FEATURES),
        "connection": connection,
        "updated_at": meta.get("updated_at"),
        "updated_by": meta.get("updated_by"),
    }


def _coerce(name: str, value: Any) -> Any:
    from pheasant.services import web_research

    if name == "exa_features":
        return web_research.word_list(name, value)
    if name == "exa_workspace_monthly_cap_dollars":
        return web_research.amount_of(name, value)
    text = str(value).strip()
    if not text:
        raise InvalidRequest(f"web search {name} must name a connection")
    return text


def update(context: ServiceContext, changes: dict[str, Any], actor: str | None) -> dict[str, Any]:
    require_permission("security.manage")
    from pheasant.services import setting_scopes

    if not isinstance(changes, dict) or not changes:
        raise InvalidRequest("name a web search setting to change: " + ", ".join(CHANGEABLE))
    unknown = sorted(set(changes) - set(CHANGEABLE))
    if unknown:
        raise InvalidRequest(
            f"unknown web search setting(s): {', '.join(unknown)}; known: {', '.join(CHANGEABLE)}"
        )
    defaults = AssistantWebSettings()
    with _bound(context, None):
        where = setting_scopes.target(context, SECTION, CHANGEABLE, asdict(defaults))
        coerced = {
            name: (None if value is None else _coerce(name, value))
            for name, value in changes.items()
        }
        overlay = setting_scopes.apply(where, coerced)
        known = {f.name for f in fields(AssistantWebSettings)}
        try:
            replace(defaults, **{k: v for k, v in overlay.items() if k in known})
        except (TypeError, ValueError) as exc:
            raise InvalidRequest(str(exc)) from exc
        setting_scopes.store(context, where, SECTION, overlay, actor)
    return describe(context)


def _dollars_of(micros: int) -> float:
    return round(micros / 1_000_000, 6)


def exa_status(context: ServiceContext, knowledge_base: str | None = None) -> dict[str, Any]:
    from pheasant.persistence import exa_calls
    from pheasant.telemetry.spend import month_start
    from pheasant.telemetry.usage import workspace_token

    with _bound(context, knowledge_base):
        settings = workspace_settings(context, knowledge_base)
        connection = _connection(context, settings.exa_connection)
        token = workspace_token(workspace_scope.workspace())
    kb_id = context.knowledge_base(knowledge_base)
    month = month_start()
    spent = workspace_spent = 0
    state = getattr(context, "state", None)
    if state is not None:
        try:
            with workspace_scope.pool():
                spent = exa_calls.spent_micros(state, workspace=token, kb_id=kb_id, since_day=month)
                workspace_spent = exa_calls.spent_micros(
                    state, workspace=token, kb_id=None, since_day=month
                )
        except Exception:
            spent = workspace_spent = 0
    cap = settings.exa_monthly_cap_dollars
    workspace_cap = settings.exa_workspace_monthly_cap_dollars
    over = (cap is not None and _dollars_of(spent) >= cap) or (
        workspace_cap is not None and _dollars_of(workspace_spent) >= workspace_cap
    )
    return {
        "connected": connection["connected"],
        "connection": settings.exa_connection,
        "reason": "" if connection["connected"] else "EXA_NOT_CONNECTED",
        "month": month[:7],
        "spent_dollars": _dollars_of(spent),
        "cap_dollars": cap,
        "workspace_spent_dollars": _dollars_of(workspace_spent),
        "workspace_cap_dollars": workspace_cap,
        "over_cap": bool(over),
    }


FEATURE_GROUPS = {
    "answer": "answers",
    "agentic": "answers",
    "search": "answers",
    "similar": "answers",
    "page_history": "answers",
    "gtm": "gtm",
    "webset_preview": "websets",
    "webset_sync": "websets",
}
PASSAGE_FEATURES = ("answer", "agentic", "search", "similar")


def _private(context: ServiceContext, kb_id: str) -> bool:
    from pheasant.services import kb_scope

    try:
        row = kb_scope.lifecycle_row(context.state, kb_id)
    except Exception:
        return False
    return str((row or {}).get("visibility") or "") == "private"


def _guard(context: ServiceContext, kb_id: str, token: str, settings: AssistantWebSettings) -> Any:
    from pheasant.persistence import exa_calls
    from pheasant.telemetry.spend import GUARD, month_start
    from pheasant.web.exa import estimate_micros

    def check(search_type: str, count: int) -> str | None:
        if GUARD.suspended():
            return "the region is suspended"
        if GUARD.over() is not None:
            return "the region's monthly spend limit is reached"
        estimate = estimate_micros(search_type, count)
        month = month_start()
        cap = settings.exa_monthly_cap_dollars
        workspace_cap = settings.exa_workspace_monthly_cap_dollars
        if cap is None and workspace_cap is None:
            return None
        with workspace_scope.pool():
            if cap is not None:
                spent = exa_calls.spent_micros(
                    context.state, workspace=token, kb_id=kb_id, since_day=month
                )
                if spent + estimate > cap * 1_000_000:
                    return (
                        f"this knowledge base's Exa cap of ${cap:g} a month is reached "
                        f"(${_dollars_of(spent):.2f} spent)"
                    )
            if workspace_cap is not None:
                spent = exa_calls.spent_micros(
                    context.state, workspace=token, kb_id=None, since_day=month
                )
                if spent + estimate > workspace_cap * 1_000_000:
                    return (
                        f"this workspace's Exa cap of ${workspace_cap:g} a month is reached "
                        f"(${_dollars_of(spent):.2f} spent)"
                    )
        return None

    return check


def client_for(
    context: ServiceContext,
    kb_id: str,
    workspace: str,
    settings: AssistantWebSettings,
    feature: str,
    caller: str | None,
    connection: str | None = None,
) -> Any:
    from pheasant.connections import resolve
    from pheasant.telemetry.usage import current_channel
    from pheasant.web import exa_ledger

    if FEATURE_GROUPS.get(feature) not in settings.exa_features:
        return None
    name = connection or settings.exa_connection
    key = resolve.exact_secret(name, workspace)
    if not key:
        return None
    return exa_ledger.client(
        context.state,
        key,
        settings,
        workspace=workspace,
        kb_id=kb_id,
        feature=feature,
        connection=name,
        caller=caller or current_channel(),
        redacted=_private(context, kb_id),
    )


def _exa(
    context: ServiceContext,
    kb_id: str,
    workspace: str,
    settings: AssistantWebSettings,
    feature: str,
    caller: str | None,
    as_of: str | None = None,
) -> Any:
    from pheasant.telemetry.usage import workspace_token
    from pheasant.web import exa

    client = client_for(context, kb_id, workspace, settings, feature, caller)
    if client is None:
        return None
    return exa.ExaSearch(
        client,
        search_type=settings.exa_type,
        passages=settings.exa_passages and feature in PASSAGE_FEATURES,
        guard=_guard(context, kb_id, workspace_token(workspace), settings),
        over_cap_final=settings.exa_over_cap == "refuse",
        timeout=settings.exa_timeout_seconds,
        as_of=as_of,
    )


def searxng_connected(context: ServiceContext, knowledge_base: str | None = None) -> bool:
    from pheasant.services.workspaces import workspace_of_kb
    from pheasant.web import search

    kb_id = context.knowledge_base(knowledge_base)
    with workspace_scope.bind(workspace_of_kb(context, kb_id)):
        settings = workspace_settings(context, kb_id)
    return search.provider_for(replace(settings, provider="searxng")) is not None


def provider_chain(
    context: ServiceContext,
    knowledge_base: str | None,
    feature: str,
    *,
    caller: str | None = None,
    as_of: str | None = None,
) -> Any | None:
    from pheasant.services.workspaces import workspace_of_kb
    from pheasant.web import search

    kb_id = context.knowledge_base(knowledge_base)
    workspace = workspace_of_kb(context, kb_id)
    with workspace_scope.bind(workspace):
        settings = workspace_settings(context, kb_id)
    built: list[Any] = []
    for name in settings.provider_order():
        if name == "searxng" and as_of:
            provider = None
        elif name == "searxng":
            provider = search.provider_for(replace(settings, provider="searxng"))
        elif name == "exa":
            provider = _exa(context, kb_id, workspace, settings, feature, caller, as_of)
        else:
            provider = None
        if provider is not None:
            built.append(provider)
    if not built:
        return None
    if len(built) == 1 and getattr(built[0], "name", "") == "searxng":
        return built[0]
    return search.ProviderChain(built)
