from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pheasant.config.media import PER_KB
from pheasant.persistence import workspace_scope
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest

WORKSPACE = "workspace"
KNOWLEDGE_BASE = "knowledge_base"
POOL = "pool"
SCOPES = (WORKSPACE, KNOWLEDGE_BASE)
SCOPE_KEY = "scope"


@dataclass(frozen=True)
class Section:
    name: str
    label: str
    scope: str
    per_kb: tuple[str, ...] = ()
    where: str = "Admin"


SECTIONS: dict[str, Section] = {
    s.name: s
    for s in (
        Section(
            "web_research",
            "Web research",
            KNOWLEDGE_BASE,
            (
                "mode",
                "keep",
                "max_pages",
                "results_per_search",
                "providers",
                "exa_type",
                "exa_passages",
                "exa_monthly_cap_dollars",
                "exa_over_cap",
            ),
            "Admin > Answers and models > Web search",
        ),
        Section(
            "web_search",
            "Web search providers",
            WORKSPACE,
            (),
            "Admin > Answers and models > Web search",
        ),
        Section(
            "answer_reuse",
            "Answer reuse",
            KNOWLEDGE_BASE,
            ("mode", "ttl_seconds"),
            "Admin > Answers and models > Kept answers and live sources",
        ),
        Section(
            "live_sources",
            "Live sources",
            KNOWLEDGE_BASE,
            ("enabled", "default"),
            "Admin > Answers and models > Kept answers and live sources",
        ),
        Section(
            "artifacts",
            "Artifacts",
            KNOWLEDGE_BASE,
            ("auto_save", "index_on_save"),
            "Admin > Answers and models > Saved reports",
        ),
        Section(
            "content_guard",
            "Sensitive content guard",
            KNOWLEDGE_BASE,
            ("enabled", "actions", "custom_patterns", "disabled"),
            "Admin > Knowledge bases > Content guard",
        ),
        Section(
            "wiki",
            "Living wiki",
            KNOWLEDGE_BASE,
            ("enabled", "publishing"),
            "Admin > Knowledge bases > Wiki",
        ),
        Section(
            "media",
            "Pages, pictures and video",
            KNOWLEDGE_BASE,
            PER_KB,
            "Admin > Knowledge bases > Pages, pictures and video",
        ),
        Section("knowledge_gaps_scan", "Knowledge gap scan", KNOWLEDGE_BASE, (), "Quality"),
        Section("session_policy", "Sessions", POOL, (), "Admin > People and access"),
        Section("agents", "Work that runs by itself", POOL, (), "Admin > Agents"),
        Section("workspace_agent", "Workspace agent", WORKSPACE, (), "Scheduled > Workspace"),
        Section("agent_session", "Agent and Ask sessions", WORKSPACE, (), "Admin > Agents"),
        Section(
            "region_controls",
            "Kill switch and spend",
            POOL,
            (),
            "Admin > Spending and records > Limits",
        ),
        Section("model_prices", "Model prices", POOL, (), "Admin > Answers and models > Models"),
        Section(
            "model_defaults", "Default models", WORKSPACE, (), "Admin > Answers and models > Models"
        ),
        Section(
            "model_routing", "Model routing", WORKSPACE, (), "Admin > Answers and models > Models"
        ),
        Section("models", "Embedding model", POOL, (), "Admin > Answers and models > Models"),
        Section("sync_schedule", "Default sync cadence", POOL, (), "Syncs"),
    )
}


def workspace_key(context: ServiceContext) -> str:
    return workspace_scope.settings_key(context.config.knowledge_base_id)


def require_pool(context: ServiceContext, label: str) -> None:
    from pheasant.services.errors import OperatorRequired
    from pheasant.services.usage import is_operator

    if workspace_scope.is_pool() or is_operator(context.config):
        return
    raise OperatorRequired(f"change {label}, which every workspace of this region shares")


def section(name: str) -> Section:
    found = SECTIONS.get(name)
    if found is None:
        return Section(name, name.replace("_", " ").capitalize(), WORKSPACE)
    return found


def pooled(context: ServiceContext, knowledge_base: str | None = None) -> str | None:
    kb_id = context.knowledge_base(knowledge_base)
    return None if kb_id == context.config.knowledge_base_id else kb_id


def _readable(context: ServiceContext, knowledge_base: str | None) -> str:
    from pheasant.services import fluid_cut, kb_scope

    name = (knowledge_base or "").strip() or kb_scope.requested()
    if name and fluid_cut.is_virtual(context, name):
        return context.config.knowledge_base_id
    return context.knowledge_base(knowledge_base)


def _row(context: ServiceContext, kb_id: str, name: str) -> tuple[dict[str, Any], dict[str, Any]]:
    state = getattr(context, "state", None)
    if state is None:
        return {}, {}
    rows = state.rows(
        "SELECT data_json, updated_at, updated_by FROM region_settings WHERE kb_id=? AND section=?",
        (kb_id, name),
    )
    if not rows:
        return {}, {}
    row = dict(rows[0])
    try:
        data = json.loads(row.get("data_json") or "{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    return data, {"updated_at": row.get("updated_at"), "updated_by": row.get("updated_by")}


def read(
    context: ServiceContext,
    name: str,
    allowed: Any,
    knowledge_base: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    spec = section(name)
    keep = set(allowed)
    if spec.scope == POOL:
        with workspace_scope.pool():
            data, meta = _row(context, context.config.knowledge_base_id, name)
    else:
        data, meta = _row(context, workspace_key(context), name)
    overlay = {k: v for k, v in data.items() if k in keep}
    readable = _readable(context, knowledge_base)
    out_meta: dict[str, Any] = {
        **meta,
        "scope": spec.scope,
        "per_knowledge_base": list(spec.per_kb),
        "knowledge_base": readable,
        "overrides": [],
    }
    configured = context.config.knowledge_base_id
    kb_id = readable if spec.scope == KNOWLEDGE_BASE and readable != configured else None
    if kb_id is not None:
        own, own_meta = _row(context, kb_id, name)
        own = {k: v for k, v in own.items() if k in keep and k in spec.per_kb}
        overlay.update(own)
        out_meta["overrides"] = sorted(own)
        if own_meta:
            out_meta["override_updated_at"] = own_meta.get("updated_at")
            out_meta["override_updated_by"] = own_meta.get("updated_by")
    return overlay, out_meta


def of_workspace(context: ServiceContext, name: str, allowed: Any) -> dict[str, Any]:
    data, _meta = _row(context, workspace_key(context), name)
    return {key: value for key, value in data.items() if key in set(allowed)}


def split_scope(changes: Any) -> tuple[dict[str, Any], str | None]:
    if not isinstance(changes, dict):
        return changes, None
    changes = dict(changes)
    scope = changes.pop(SCOPE_KEY, None)
    if scope is None:
        return changes, None
    scope = str(scope).strip().lower().replace("-", "_")
    if scope in {"kb", "knowledgebase"}:
        scope = KNOWLEDGE_BASE
    if scope not in SCOPES:
        raise InvalidRequest(f"scope must be one of {', '.join(SCOPES)}; got {scope!r}")
    return changes, scope


@dataclass
class Target:
    kb_id: str
    override: bool
    data: dict[str, Any]
    inherited: dict[str, Any]


def target(
    context: ServiceContext,
    name: str,
    allowed: Any,
    defaults: dict[str, Any],
    knowledge_base: str | None = None,
    scope: str | None = None,
    changes: dict[str, Any] | None = None,
) -> Target:
    spec = section(name)
    keep = set(allowed)
    configured = workspace_key(context)
    if spec.scope == POOL:
        require_pool(context, spec.label.lower())
        configured = context.config.knowledge_base_id
    kb_id = pooled(context, knowledge_base)
    if kb_id is not None:
        from pheasant.services.private_visibility import require_open

        require_open(context, kb_id)
    if scope == KNOWLEDGE_BASE and spec.scope in (WORKSPACE, POOL):
        raise InvalidRequest(
            f"{spec.label} is workspace-wide: one value for every knowledge base "
            f"(changed in {spec.where})"
        )
    if scope == KNOWLEDGE_BASE and kb_id is None:
        raise InvalidRequest(
            f"the configured knowledge base's {spec.label.lower()} are the workspace "
            "defaults; name a pooled knowledge base to override them, or use scope 'workspace'"
        )
    override = spec.scope == KNOWLEDGE_BASE and kb_id is not None and scope != WORKSPACE
    if override:
        names = set(changes or ())
        shared = sorted(names - set(spec.per_kb))
        if shared and scope == KNOWLEDGE_BASE:
            raise InvalidRequest(
                f"{', '.join(shared)} {'is' if len(shared) == 1 else 'are'} workspace-wide in "
                f"{spec.label.lower()}; a knowledge base may override "
                f"{', '.join(spec.per_kb) or 'nothing'}"
            )
        if shared:
            raise InvalidRequest(
                f"{', '.join(shared)} {'is' if len(shared) == 1 else 'are'} workspace-wide; "
                "send them with scope 'workspace'"
            )
        own, _meta = _row(context, kb_id, name)
        ws, _ = _row(context, configured, name)
        return Target(
            kb_id=kb_id,
            override=True,
            data={k: v for k, v in own.items() if k in keep and k in spec.per_kb},
            inherited={**defaults, **{k: v for k, v in ws.items() if k in keep}},
        )
    ws, _ = _row(context, configured, name)
    return Target(
        kb_id=configured,
        override=False,
        data={k: v for k, v in ws.items() if k in keep},
        inherited=dict(defaults),
    )


def apply(target: Target, coerced: dict[str, Any]) -> dict[str, Any]:
    data = dict(target.data)
    for key, value in coerced.items():
        if value is None:
            data.pop(key, None)
            continue
        data[key] = value
        if value == target.inherited.get(key):
            data.pop(key)
    return data


def store(
    context: ServiceContext, target: Target, name: str, data: dict[str, Any], actor: str | None
) -> None:
    if target.override and not data:
        context.state.execute(
            "DELETE FROM region_settings WHERE kb_id=? AND section=?", (target.kb_id, name)
        )
        return
    now = datetime.now(UTC).isoformat(timespec="seconds")
    if section(name).scope == POOL:
        require_pool(context, section(name).label.lower())
        with workspace_scope.pool():
            _write(context, target.kb_id, name, data, now, actor)
        return
    _write(context, target.kb_id, name, data, now, actor)


def _write(
    context: ServiceContext,
    kb_id: str,
    name: str,
    data: dict[str, Any],
    now: str,
    actor: str | None,
) -> None:
    context.state.execute(
        "INSERT INTO region_settings(kb_id, section, data_json, updated_at, updated_by) "
        "VALUES(?,?,?,?,?) ON CONFLICT(kb_id, section) DO UPDATE SET "
        "data_json=excluded.data_json, updated_at=excluded.updated_at, "
        "updated_by=excluded.updated_by",
        (kb_id, name, json.dumps(data), now, actor),
    )


def catalog(context: ServiceContext, knowledge_base: str | None = None) -> dict[str, Any]:
    kb_id = pooled(context, knowledge_base)
    rows: list[dict[str, Any]] = []
    for spec in SECTIONS.values():
        overrides: list[str] = []
        if kb_id is not None and spec.scope == KNOWLEDGE_BASE and spec.per_kb:
            own, _ = _row(context, kb_id, spec.name)
            overrides = sorted(k for k in own if k in spec.per_kb)
        rows.append(
            {
                "section": spec.name,
                "label": spec.label,
                "scope": spec.scope,
                "per_knowledge_base": list(spec.per_kb),
                "where": spec.where,
                "overrides": overrides,
            }
        )
    return {
        "knowledge_base": context.knowledge_base(knowledge_base),
        "configured": context.config.knowledge_base_id,
        "sections": rows,
    }
