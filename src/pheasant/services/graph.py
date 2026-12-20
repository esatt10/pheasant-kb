from __future__ import annotations

from typing import Any

from pheasant.graph.traversal import neighbors, slice_
from pheasant.services import ServiceContext
from pheasant.services.errors import NotPermitted

__all__ = [
    "explain_node",
    "file_summary",
    "neighbor_filter",
    "neighbors",
    "repo_map",
    "require_readable",
    "slice_",
]


def explain_node(context: ServiceContext, node_id: str) -> dict[str, Any]:
    attrs = context.graph.nodes.get(node_id)
    if attrs is None:
        return {"node_id": node_id, "explanation": "Node is not present in the current graph."}
    node = dict(attrs)
    return {
        "node_id": node_id,
        "type": node.get("type"),
        "label": node.get("label"),
        "explanation": f"{node.get('label')} is a {node.get('type')} node indexed by pheasant.",
        "provenance": node.get("provenance"),
        "node": node,
    }


def require_readable(
    context: ServiceContext,
    artifact_id: str | None,
    principal: str | None,
    principal_groups: list[str] | None = None,
) -> None:
    security = context.config.security
    if not security.acl_enforced:
        return
    from pheasant.security.acl import is_allowed

    identities = _identities(context, principal, principal_groups)
    default_public = security.default_visibility != "private"
    acls = context.state.artifact_acls([artifact_id]) if artifact_id else {}
    if artifact_id not in acls:
        raise NotPermitted
    if not is_allowed(acls[artifact_id], identities, default_public=default_public):
        raise NotPermitted


def _identities(
    context: ServiceContext, principal: str | None, principal_groups: list[str] | None
) -> Any:
    from pheasant.security.acl import expand_principal
    from pheasant.security.authorization import scoped_principal

    principal, principal_groups = scoped_principal(principal, principal_groups)
    security = context.config.security
    identities = expand_principal(principal, principal_groups, security.groups)
    if identities is not None and principal:
        from pheasant.security.idp import fresh_idp_groups

        identities |= fresh_idp_groups(context.state, principal, security.idp)
    return identities


def neighbor_filter(
    context: ServiceContext,
    principal: str | None,
    principal_groups: list[str] | None = None,
) -> Any:
    security = context.config.security
    if not security.acl_enforced:
        return None
    from pheasant.security.acl import acl_subject, is_allowed

    identities = _identities(context, principal, principal_groups)
    default_public = security.default_visibility != "private"

    def subject(item: dict[str, Any]) -> str:
        node = item.get("node") or {}
        return acl_subject(str(item["node_id"]), node.get("type"), node.get("artifact_id"))

    def admit(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
        acls = context.state.artifact_acls(sorted({subject(item) for item in found}))
        kept = []
        for item in found:
            key = subject(item)
            if key in acls and is_allowed(acls[key], identities, default_public=default_public):
                kept.append(item)
        return kept

    return admit


def file_summary(
    context: ServiceContext,
    path: str,
    source_name: str | None = None,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
) -> dict[str, Any]:
    in_source = " AND artifacts.source_id=?" if source_name is not None else ""
    params = (path, source_name) if source_name is not None else (path,)
    rows = context.state.rows(
        f"""SELECT artifacts.*,
        (SELECT GROUP_CONCAT(summary, '\n') FROM
            (SELECT summary FROM chunks WHERE artifact_id=artifacts.id
             ORDER BY chunk_index)) AS summary,
        (SELECT GROUP_CONCAT(text, '\n\n') FROM
            (SELECT text FROM chunks WHERE artifact_id=artifacts.id
             ORDER BY chunk_index)) AS content
        FROM artifacts
        WHERE artifacts.relative_path=?{in_source}
        LIMIT 1""",
        params,
    )
    if not rows:
        return {"path": path, "summary": None}
    require_readable(context, str(rows[0]["id"]), principal, principal_groups)
    return dict(rows[0])


def repo_map(context: ServiceContext, source_name: str, depth: int = 3) -> dict[str, Any]:
    rows = context.state.rows(
        "SELECT relative_path,type,size_bytes FROM artifacts "
        "WHERE source_id=? ORDER BY relative_path",
        (source_name,),
    )
    return {"source_name": source_name, "files": [dict(row) for row in rows]}
