from __future__ import annotations

from typing import Any

from pheasant.persistence import workspace_scope
from pheasant.registry.kb_names import KB_ID
from pheasant.security.authorization import require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, audit, kb_scope
from pheasant.services.errors import (
    InvalidRequest,
    ServedNotKeepable,
    ServedQueryOnly,
    UnknownKnowledgeBase,
)
from pheasant.services.served_gate import ended, load, paused
from pheasant.services.served_limits import now

ACTIVE = "active"


def me() -> str:
    identity = current_identity()
    return str(identity.principal).lower() if identity is not None else ""


def row(state: Any, name: str | None) -> dict[str, Any] | None:
    name = (name or "").strip()
    if not name or not KB_ID.match(name):
        return None

    def read() -> dict[str, Any] | None:
        rows = state.rows("SELECT * FROM served_links WHERE name=?", (name,))
        return dict(rows[0]) if rows else None

    return kb_scope._cached(state, f"served:{name}", read)


def find(context: Any, name: str | None) -> dict[str, Any] | None:
    config = context.config
    if not name or name in (config.knowledge_base_id, config.knowledge_base_alias):
        return None
    if kb_scope.lifecycle_row(context.state, name) is not None:
        return None
    held = row(context.state, name)
    if held is None:
        return None
    if workspace_scope.current() not in (workspace_scope.ALL, str(held["workspace_id"])):
        return None
    if held["person"] and held["person"] != me():
        return None
    return held


def refuse(context: Any, name: str) -> None:
    if find(context, name) is not None:
        raise ServedQueryOnly(name)


def refuse_keeping(context: Any, name: str | None) -> None:
    if find(context, (name or "").strip() or kb_scope.requested()) is not None:
        raise ServedNotKeepable(str(name or kb_scope.requested()))


def mine(context: Any) -> list[dict[str, Any]]:
    scope = workspace_scope.current()
    rows = context.state.rows("SELECT * FROM served_links ORDER BY name")
    return [
        dict(r)
        for r in rows
        if scope in (workspace_scope.ALL, str(r["workspace_id"]))
        and (not r["person"] or r["person"] == me())
    ]


def opted_in(context: Any) -> list[str]:
    return [
        str(link["name"])
        for link in mine(context)
        if link["in_workspace_search"] and status_of(context, link)[0] == ACTIVE
    ]


def status_of(context: Any, link: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    grant = load(context.state, str(link["grant_id"]))
    if grant is None or ended(grant):
        return "ended", grant
    if grant["status"] != ACTIVE:
        return "waiting", grant
    with workspace_scope.pool():
        return ("paused" if paused(context, grant) else ACTIVE), grant


def _next(status: str, grant: dict[str, Any] | None) -> dict[str, Any] | None:
    serving = "someone at the company that serves it"
    if status == "waiting":
        return {"action": "confirm your company", "who": [serving]}
    if status == "paused":
        return {"action": "resume it", "who": [serving]}
    if status == "ended":
        return {"action": "send a new invitation", "who": [serving]}
    return None


def _company(context: Any, grant: dict[str, Any]) -> str | None:
    from pheasant.services import workspaces

    wanted = grant.get("workspace_id")
    row = next((r for r in workspaces.directory(context) if r["workspace_id"] == wanted), {})
    return str(row.get("name") or wanted) if wanted else None


def entry(context: Any, link: dict[str, Any]) -> dict[str, Any]:
    status, grant = status_of(context, link)
    held = grant or {}
    return {
        "id": str(link["name"]),
        "name": str(held.get("name") or link["name"]),
        "description": None,
        "updated_at": str(link["updated_at"]),
        "source_count": 0,
        "status": "served",
        "last_indexed_at": None,
        "documents": 0,
        "bytes": 0,
        "kind": "served",
        "lifecycle": "active" if status != "ended" else "archived",
        "visibility": "owner" if link["person"] else "everyone",
        "owner": None,
        "expires_at": held.get("ends_at"),
        "purge_after": None,
        "pinned": False,
        "created_at": str(link["created_at"]),
        "copied_from": None,
        "read_only": True,
        "served": {
            "status": status,
            "by": None if link["person"] else _company(context, held),
            "mode": held.get("mode"),
            "ends_at": held.get("ends_at"),
            "in_workspace_search": bool(link["in_workspace_search"]),
            "keep_words": bool(link["keep_words"]),
            "next": _next(status, grant),
        },
    }


def entries(context: Any) -> list[dict[str, Any]]:
    return [entry(context, link) for link in mine(context)]


def _own(context: ServiceContext, name: str) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = find(context, name)
    if held is None:
        raise UnknownKnowledgeBase(name)
    if not held["person"]:
        require_permission("security.manage")
    return held


def change(
    context: ServiceContext,
    name: str,
    *,
    in_workspace_search: bool | None = None,
    keep_words: bool | None = None,
) -> dict[str, Any]:
    held = _own(context, name)
    if in_workspace_search is None and keep_words is None:
        raise InvalidRequest("send in_workspace_search or keep_words")
    search = held["in_workspace_search"] if in_workspace_search is None else in_workspace_search
    words = held["keep_words"] if keep_words is None else keep_words
    context.state.execute(
        "UPDATE served_links SET in_workspace_search=?, keep_words=?, updated_at=? WHERE name=?",
        (int(bool(search)), int(bool(words)), now(), name),
    )
    kb_scope.invalidate()
    audit.record(
        context.state,
        "grant.link_changed",
        "grant",
        str(held["grant_id"]),
        details={"name": name, "in_workspace_search": bool(search), "keep_words": bool(words)},
    )
    return entry(context, {**held, "in_workspace_search": search, "keep_words": words})


def leave(context: ServiceContext, name: str) -> dict[str, Any]:
    held = _own(context, name)
    context.state.execute("DELETE FROM served_links WHERE name=?", (name,))
    context.state.execute(
        "UPDATE served_grants SET status='ended', ended_by=?, ended_at=?, updated_at=? "
        "WHERE grant_id=? AND status<>'ended'",
        ("the other side", now(), now(), held["grant_id"]),
    )
    kb_scope.invalidate()
    audit.record(
        context.state, "grant.left", "grant", str(held["grant_id"]), details={"name": name}
    )
    return {"knowledge_base": name, "status": "left"}
