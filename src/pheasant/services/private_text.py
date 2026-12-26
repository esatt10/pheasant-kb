from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from pheasant.services import kb_scope
from pheasant.telemetry.interactions import InteractionEvent

_KEYWORD = re.compile(r"(?<![\w@])@([a-z][a-z0-9-]{1,30})\b", re.I)
_QUESTIONS = ("question", "query", "request", "queries")


def _names(payload: Mapping[str, Any]) -> set[str]:
    found = {kb_scope.requested(), payload.get("knowledge_base")}
    several = payload.get("knowledge_bases")
    if isinstance(several, (list, tuple)):
        found.update(several)
    return {str(name) for name in found if name and isinstance(name, str)}


def _words(payload: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for name in _QUESTIONS:
        value = payload.get(name)
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, (list, tuple)):
            for item in value:
                parts.append(str(item.get("query") or "") if isinstance(item, dict) else str(item))
    return "\n".join(parts)


def _named_private(operation: str) -> bool:
    from pheasant.extensions import extension_private_operations

    named = operation.removeprefix("/api")
    return any(
        named == own or (own.startswith("/") and named.startswith(f"{own}/"))
        for own in extension_private_operations()
    )


def applies(state: Any, payload: Mapping[str, Any]) -> bool:
    from pheasant.extensions import extension_chat_commands, search_filters

    if any(payload.get(f.name) not in (None, "", []) for f in search_filters()):
        return True
    if payload.get("filters"):
        return True
    private = {name for name, (_id, c) in extension_chat_commands().items() if c.private}
    if private and private & {w.lower() for w in _KEYWORD.findall(_words(payload))}:
        return True
    for name in _names(payload):
        row = kb_scope.lifecycle_row(state, name)
        if row is not None and row.get("visibility") == "private":
            return True
    return False


def withhold(state: Any, event: InteractionEvent, payload: Mapping[str, Any]) -> None:
    try:
        if _named_private(str(event.operation or "")) or applies(state, payload):
            event.attributes["private_text"] = True
    except Exception:  # noqa: BLE001 - a doubt keeps the words out of the ledger
        event.attributes["private_text"] = True
