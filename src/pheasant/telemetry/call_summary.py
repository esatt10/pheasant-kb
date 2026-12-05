"""What a call did, said without what it carried.

One summary for both transports (``api/observation_map.py`` for an HTTP
write, ``mcp_server/observation.py`` for a tool call), so an action taken
over MCP and the same action over HTTP read alike on the ledger: ids, names
and flags kept, lists counted, settings named by key, and never a value whose
key looks like a credential.
"""

from __future__ import annotations

from typing import Any

#: Values an action summary keeps verbatim; everything else is a count or a key.
SAFE_KEYS = (
    "name",
    "source_name",
    "source_id",
    "type",
    "mode",
    "sync_mode",
    "kind",
    "dry_run",
    "enabled",
    "section",
    "wait",
    "sync_now",
    "full_scan",
    "status",
    "role",
    "days",
    "format",
)
#: Lists an action summary counts rather than copies.
COUNTED_KEYS = ("urls", "ids", "artifact_ids", "documents", "paths", "folders", "files", "names")
#: A key whose value is never recorded, whatever the route.
SECRET_MARKS = ("key", "token", "secret", "password", "credential", "authorization")
MAX_VALUE = 120


def _secret(key: str) -> bool:
    lowered = key.lower()
    return any(mark in lowered for mark in SECRET_MARKS)


def summary(path_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Path parameters, whitelisted scalar fields, and list sizes."""

    out: dict[str, Any] = {
        key: str(value)[:MAX_VALUE] for key, value in path_params.items() if not _secret(key)
    }
    for key in SAFE_KEYS:
        value = body.get(key)
        if isinstance(value, (str, int, float, bool)) and not _secret(key):
            out[key] = value if not isinstance(value, str) else value[:MAX_VALUE]
    for key in COUNTED_KEYS:
        value = body.get(key)
        if isinstance(value, list):
            out[f"{key.rstrip('s')}_count"] = len(value)
    return out


def changed_keys(path_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Which settings a write changed: their names, never their values."""

    return {**summary(path_params, {}), "changed_keys": sorted(str(k) for k in body)[:50]}


def joined_queries(queries: list[Any]) -> str:
    """A batch's queries on one row: each to 200 characters, ``; `` between."""

    texts = []
    for query in queries:
        text = query.get("query") if isinstance(query, dict) else query
        if isinstance(text, str) and text:
            texts.append(text[:200])
    return "; ".join(texts)
