"""Which of a live source's tools pheasant may call: reads, and nothing else.

A live source is read with the region's credential on behalf of whoever asked,
so a tool that changes the far system is never called, whatever the source's
allow-list says. The test is the tool's name (and its MCP annotations when the
server sends them): a name holding a write verb is a write. A server that
names a delete tool ``search`` is a server lying about it, and its own
``destructiveHint`` is read too.
"""

from __future__ import annotations

import re
from typing import Any

#: Words that make a tool a write, whatever else its name says.
WRITE_WORDS = frozenset(
    {
        "add", "admin", "approve", "archive", "assign", "close", "comment", "create",
        "delete", "destroy", "drop", "edit", "grant", "insert", "invite", "merge",
        "move", "patch", "permission", "permissions", "post", "publish", "purge",
        "put", "remove", "rename", "reply", "revoke", "send", "set", "share",
        "submit", "transfer", "trash", "update", "upload", "upsert", "write",
    }
)  # fmt: skip
#: Words that name a search, in the order a search tool is preferred.
SEARCH_WORDS = ("search", "query", "find", "lookup", "list")
#: Words that name reading one item whole.
FETCH_WORDS = ("fetch", "get", "read", "retrieve", "show", "view")


def words(name: str) -> list[str]:
    """``searchIssues`` / ``search_issues`` / ``search-issues`` -> ``[search, issues]``."""

    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name or "")
    return [w for w in re.split(r"[^a-zA-Z0-9]+", spaced.lower()) if w]


def is_write(name: str, annotations: Any = None) -> bool:
    """True when calling the tool could change the system it belongs to."""

    hints = _hints(annotations)
    if hints.get("destructiveHint") is True:
        return True
    if hints.get("readOnlyHint") is True:
        # A server that says read-only and names a write verb is not trusted on
        # the hint alone: the name still decides.
        return bool(WRITE_WORDS.intersection(words(name)))
    return bool(WRITE_WORDS.intersection(words(name)))


def allowed(name: str, annotations: Any = None, allow_list: list[str] | None = None) -> bool:
    """Whether pheasant may call ``name``: a read, and on the allow-list if one is set."""

    if is_write(name, annotations):
        return False
    return not allow_list or name in allow_list


def pick(tools: list[dict[str, Any]], prefer: tuple[str, ...], named: str | None) -> str | None:
    """The tool to use for a role: ``named`` when it is an allowed tool, else the
    first allowed tool whose name holds the earliest word of ``prefer``."""

    names = [str(tool["name"]) for tool in tools]
    if named:
        return named if named in names else None
    for word in prefer:
        for name in names:
            if word in words(name):
                return name
    return None


def query_argument(tool: dict[str, Any]) -> str:
    """The argument a search tool takes its text in: ``query`` unless its schema
    names one string property alone, or one called q/text/search/term."""

    schema = tool.get("input_schema") or {}
    properties = schema.get("properties") or {}
    for candidate in ("query", "q", "text", "search", "term", "keywords", "question"):
        if candidate in properties:
            return candidate
    strings = [name for name, spec in properties.items() if (spec or {}).get("type") == "string"]
    required = [name for name in schema.get("required") or [] if name in strings]
    return (required or strings or ["query"])[0]


def id_argument(tool: dict[str, Any]) -> str:
    """The argument a fetch tool takes an item's id in."""

    properties = (tool.get("input_schema") or {}).get("properties") or {}
    for candidate in ("id", "item_id", "uri", "url", "key", "identifier", "issue_id", "page_id"):
        if candidate in properties:
            return candidate
    required = (tool.get("input_schema") or {}).get("required") or []
    return str(required[0]) if required else "id"


def _hints(annotations: Any) -> dict[str, Any]:
    if annotations is None:
        return {}
    if isinstance(annotations, dict):
        return annotations
    dump = getattr(annotations, "model_dump", None)
    if callable(dump):
        return {k: v for k, v in dump(by_alias=True).items() if v is not None}
    return {}
