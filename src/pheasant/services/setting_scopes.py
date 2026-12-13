"""Which settings are the workspace's and which each knowledge base may set for itself.

A region serves one configured knowledge base and any pooled ones beside it
(``services/knowledge_bases.py``), and every runtime setting is a
``region_settings`` row keyed ``(kb_id, section)``. Until this module, every
writer used ``config.knowledge_base_id`` as the key, so turning web research
on while looking at ``kb-dev`` turned it on for ``kb-personal`` too, and no
surface said which settings were shared.

Each section now has a declared scope:

* ``workspace`` -- one value for every knowledge base in the region (sign-in
  and session limits, spend, prices, the model catalog's defaults, the
  embedding model, the sync schedule's default cadence).
* ``knowledge_base`` -- the workspace row is the default, and a pooled
  knowledge base may override the keys named in ``per_kb`` with a row of its
  own. Keys not named there stay workspace-wide even inside such a section,
  because they govern shared machinery (a timeout, a beat interval).

The configured knowledge base has no override row: its settings *are* the
workspace defaults, which is what every region wrote before this module, so a
region with no pooled knowledge base reads and writes exactly the rows it
always did (rule 7) and no data moves (rule 2).

A change names where it lands with an optional ``scope`` key beside the
settings (``"workspace"`` or ``"knowledge_base"``); without one it lands in
the knowledge base the call is about when the section allows that, otherwise
in the workspace. A value of ``None`` in a knowledge base's row means
"inherit the workspace's" and removes the override.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest

WORKSPACE = "workspace"
KNOWLEDGE_BASE = "knowledge_base"
SCOPES = (WORKSPACE, KNOWLEDGE_BASE)
#: The reserved key a change may carry to say where it lands.
SCOPE_KEY = "scope"


@dataclass(frozen=True)
class Section:
    name: str
    label: str
    scope: str
    #: Keys a pooled knowledge base may override. Empty for workspace sections.
    per_kb: tuple[str, ...] = ()
    #: Where the setting is changed (shown beside it, so a reader can find it).
    where: str = "Admin"


#: Every ``region_settings`` section the region writes, with its scope. A
#: section missing here is a test failure (``tests/test_setting_scopes.py``),
#: because an undeclared section is one nobody can tell is shared.
SECTIONS: dict[str, Section] = {
    s.name: s
    for s in (
        Section(
            "web_research",
            "Web research",
            KNOWLEDGE_BASE,
            ("mode", "keep", "max_pages", "results_per_search"),
            "Admin > Web research",
        ),
        Section(
            "answer_reuse",
            "Answer reuse",
            KNOWLEDGE_BASE,
            ("mode", "ttl_seconds"),
            "Admin > Answers",
        ),
        Section(
            "live_sources",
            "Live sources",
            KNOWLEDGE_BASE,
            ("enabled", "default"),
            "Admin > Live sources",
        ),
        Section(
            "artifacts",
            "Artifacts",
            KNOWLEDGE_BASE,
            ("auto_save", "index_on_save"),
            "Admin > Artifacts",
        ),
        Section(
            "content_guard",
            "Sensitive content guard",
            KNOWLEDGE_BASE,
            ("enabled", "actions", "custom_patterns", "disabled"),
            "Admin > Content guard",
        ),
        Section("knowledge_gaps_scan", "Knowledge gap scan", KNOWLEDGE_BASE, (), "Quality"),
        Section("session_policy", "Sessions", WORKSPACE, (), "Admin > Access"),
        Section("region_controls", "Kill switch and spend", WORKSPACE, (), "Admin > Controls"),
        Section("model_prices", "Model prices", WORKSPACE, (), "Admin > Models"),
        Section("model_defaults", "Default models", WORKSPACE, (), "Admin > Models"),
        Section("model_routing", "Model routing", WORKSPACE, (), "Admin > Models"),
        Section("models", "Embedding model", WORKSPACE, (), "Admin > Models"),
        Section("sync_schedule", "Default sync cadence", WORKSPACE, (), "Syncs"),
    )
}


def section(name: str) -> Section:
    found = SECTIONS.get(name)
    if found is None:  # a section written by a newer build reads as shared
        return Section(name, name.replace("_", " ").capitalize(), WORKSPACE)
    return found


def pooled(context: ServiceContext, knowledge_base: str | None = None) -> str | None:
    """The pooled knowledge base a call is about, or ``None`` for the configured one."""

    kb_id = context.knowledge_base(knowledge_base)
    return None if kb_id == context.config.knowledge_base_id else kb_id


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
    """The changes in force for the call's knowledge base, and where they came from.

    Returns the merged overlay (workspace row, then the knowledge base's own
    overrides) and its metadata: ``scope``, the ``knowledge_base`` read for,
    and ``overrides`` -- the keys that knowledge base set for itself.
    """

    spec = section(name)
    keep = set(allowed)
    data, meta = _row(context, context.config.knowledge_base_id, name)
    overlay = {k: v for k, v in data.items() if k in keep}
    out_meta: dict[str, Any] = {
        **meta,
        "scope": spec.scope,
        "per_knowledge_base": list(spec.per_kb),
        "knowledge_base": context.knowledge_base(knowledge_base),
        "overrides": [],
    }
    kb_id = pooled(context, knowledge_base) if spec.scope == KNOWLEDGE_BASE else None
    if kb_id is not None:
        own, own_meta = _row(context, kb_id, name)
        own = {k: v for k, v in own.items() if k in keep and k in spec.per_kb}
        overlay.update(own)
        out_meta["overrides"] = sorted(own)
        if own_meta:
            out_meta["override_updated_at"] = own_meta.get("updated_at")
            out_meta["override_updated_by"] = own_meta.get("updated_by")
    return overlay, out_meta


def split_scope(changes: Any) -> tuple[dict[str, Any], str | None]:
    """The settings to change, and the ``scope`` the caller named (if any)."""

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
    """The row a change lands in."""

    kb_id: str
    #: ``True`` when it is a knowledge base's override row, not the workspace's.
    override: bool
    #: What that row holds now (filtered to the section's keys).
    data: dict[str, Any]
    #: What a key in this row falls back to when the row does not set it.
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
    """Where a change to ``name`` lands, refusing a change the scope cannot hold."""

    spec = section(name)
    keep = set(allowed)
    configured = context.config.knowledge_base_id
    kb_id = pooled(context, knowledge_base)
    if scope == KNOWLEDGE_BASE and spec.scope == WORKSPACE:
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
            # A mixed change with no scope named: the shared keys go to the
            # workspace, which only an explicit 'workspace' may do from inside
            # a pooled knowledge base, so say so rather than guess.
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
    """The row after ``coerced``: ``None`` inherits, a value equal to what it
    would inherit is dropped, so "what did somebody change" stays answerable."""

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
    context.state.execute(
        "INSERT INTO region_settings(kb_id, section, data_json, updated_at, updated_by) "
        "VALUES(?,?,?,?,?) ON CONFLICT(kb_id, section) DO UPDATE SET "
        "data_json=excluded.data_json, updated_at=excluded.updated_at, "
        "updated_by=excluded.updated_by",
        (target.kb_id, name, json.dumps(data), now, actor),
    )


def catalog(context: ServiceContext, knowledge_base: str | None = None) -> dict[str, Any]:
    """Every section's scope, and which a knowledge base overrides now.

    The Admin page's scope selector and the generated MCP instructions read
    this, so "what is shared" has one answer.
    """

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
