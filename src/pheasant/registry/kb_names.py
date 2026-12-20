from __future__ import annotations

import re
from typing import Any

SEP = "~"

KB_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,46}[a-z0-9]$")


def qualify(kb_id: str, name: str, configured: str) -> str:
    if kb_id == configured or not name:
        return name
    if owner_of(name, configured) == kb_id:
        return name
    return f"{kb_id}{SEP}{name}"


def owner_of(name: str, configured: str) -> str:
    prefix, sep, rest = str(name or "").partition(SEP)
    if sep and rest and KB_ID.match(prefix):
        return prefix
    return configured


def local_name(name: str) -> str:
    prefix, sep, rest = str(name or "").partition(SEP)
    return rest if sep and rest and KB_ID.match(prefix) else str(name or "")


CACHE: dict[tuple[int, str], tuple[float, object]] = {}


def invalidate() -> None:
    CACHE.clear()


def owned_source_names(state: Any, kb_id: str, configured: str) -> list[str]:
    rows = state.rows(
        "SELECT s.name FROM sources s WHERE s.knowledge_base_id=? "
        "AND NOT EXISTS (SELECT 1 FROM removed_sources r WHERE r.source_id=s.id) "
        "ORDER BY s.name",
        (kb_id,),
    )
    return [str(row["name"]) for row in rows if owner_of(str(row["name"]), configured) == kb_id]


def pooled_source_names(state: Any, configured: str) -> list[str]:
    rows = state.rows(
        "SELECT s.name FROM sources s JOIN knowledge_base_lifecycle l "
        "ON l.kb_id=s.knowledge_base_id WHERE s.knowledge_base_id<>? ORDER BY s.name",
        (configured,),
    )
    return [str(row["name"]) for row in rows]
