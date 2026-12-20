from __future__ import annotations

import json
from typing import Any

from pheasant.security.acl import normalize_acl

SHARING_CONNECTORS = frozenset({"gdrive", "sharepoint"})

SCOPE = "permissions:{name}"

UPDATE_BATCH = 500


def refresh(state: Any, source_name: str, connector_type: str, items: list[Any]) -> dict:
    if connector_type not in SHARING_CONNECTORS:
        return {}
    wanted: dict[str, str | None] = {}
    for item in items:
        metadata = getattr(item, "metadata", None) or {}
        if "acl" not in metadata:
            continue
        doc = normalize_acl(connector_type, metadata.get("acl"))
        wanted[str(item.relative_path)] = json.dumps(doc, sort_keys=True) if doc else None
    if not wanted:
        return {}
    stored = {
        str(row["relative_path"]): row["acl"]
        for row in state.rows(
            "SELECT relative_path, acl FROM artifacts WHERE source_id=?", (source_name,)
        )
    }
    changes = [
        (acl, source_name, path)
        for path, acl in wanted.items()
        if path in stored and stored[path] != acl
    ]
    for start in range(0, len(changes), UPDATE_BATCH):
        with state.conn:
            state.conn.executemany(
                "UPDATE artifacts SET acl=? WHERE source_id=? AND relative_path=?",
                changes[start : start + UPDATE_BATCH],
            )
    summary = _summarize(wanted.values())
    from pheasant.ingestion.pipeline import utc_now

    summary["read_at"] = utc_now()
    summary["changed"] = len(changes)
    state.set_fingerprint(
        SCOPE.format(name=source_name), json.dumps(summary, sort_keys=True), summary["read_at"]
    )
    return {"permissions": {"files": summary["files"], "changed": len(changes)}}


def _summarize(acls: Any) -> dict:
    files = public = organization = restricted = 0
    groups: set[str] = set()
    for raw in acls:
        files += 1
        doc = json.loads(raw) if raw else {}
        allow = list(doc.get("allow") or [])
        if doc.get("public"):
            public += 1
        elif "group:organization" in allow or any(p.startswith("domain:") for p in allow):
            organization += 1
        else:
            restricted += 1
        groups.update(p for p in allow if p.startswith("group:") and p != "group:organization")
    return {
        "files": files,
        "anyone": public,
        "organization": organization,
        "named_people": restricted,
        "groups": sorted(groups),
    }


def describe(state: Any, config: Any, source_name: str, connector_type: str) -> dict | None:
    if connector_type not in SHARING_CONNECTORS:
        return None
    security = config.security
    raw = state.get_fingerprint(SCOPE.format(name=source_name))
    if not raw:
        return {
            "read_at": None,
            "enforced": bool(security.acl_enforced),
            "refresh": "every incremental sync",
        }
    summary = json.loads(raw)
    known = {g for groups in (security.groups or {}).values() for g in groups}
    known |= {str(row[0]) for row in state.rows("SELECT DISTINCT group_name FROM idp_groups")}
    known = {g if g.startswith("group:") else f"group:{g}" for g in known}
    groups = list(summary.pop("groups", []))
    summary.update(
        enforced=bool(security.acl_enforced),
        refresh="every incremental sync",
        groups=len(groups),
        unresolved_groups=[g for g in groups if g not in known][:50],
    )
    return summary
