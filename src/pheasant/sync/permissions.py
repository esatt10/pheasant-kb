"""Sharing that follows the source: refreshed on every incremental sync.

A Drive or SharePoint file's sharing can change while its bytes do not, and
the sync skips an unchanged file before reading it, so the ACL written when it
was indexed would stay as it was. :func:`refresh` closes that gap from the
listing alone: each listed item already carries its sharing in
``metadata["acl"]`` (the connectors read it with the listing), so the stored
ACL of every artifact whose sharing moved is rewritten in place. No chunk,
vector or graph row is touched (PERF-3), and an unchanged refresh writes
nothing but its own summary row.

The summary -- when sharing was last read, how many files are shared with
anyone, with the organization or only with named people, and which groups the
ACLs name -- is one ``sync_fingerprints`` row per source, so it needs no new
table. :func:`describe` reads it for ``describe_source``, and adds the groups
that no directory mapping knows (``security.groups`` or the IdP sync), because
a group nobody can be a member of hides its files from everyone.
"""

from __future__ import annotations

import json
from typing import Any

from pheasant.security.acl import normalize_acl

#: Connector types whose listing carries each file's sharing.
SHARING_CONNECTORS = frozenset({"gdrive", "sharepoint"})

#: The ``sync_fingerprints`` scope of a source's sharing summary.
SCOPE = "permissions:{name}"

#: ACL rows rewritten per statement batch.
UPDATE_BATCH = 500


def refresh(state: Any, source_name: str, connector_type: str, items: list[Any]) -> dict:
    """Rewrite the stored ACL of every listed file whose sharing moved.

    Returns the sync's ``permissions`` detail (empty for a connector that reads
    no sharing, or a listing that carried none).
    """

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
    """The source's sharing state for ``describe_source``, or None when it reads none."""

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
