from __future__ import annotations

import re
from typing import Any

from pheasant.services.errors import InvalidRequest

MAX_QUERY_CHARS = 200
SCAN_LIMIT = 2000


def normalize(q: Any) -> str | None:
    if q is None:
        return None
    text = str(q).strip()
    if not text:
        return None
    if len(text) > MAX_QUERY_CHARS:
        raise InvalidRequest(f"q is limited to {MAX_QUERY_CHARS} characters")
    return text


def pattern(q: str) -> re.Pattern[str]:
    body = "".join(
        ".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in q.casefold()
    )
    return re.compile(body, re.DOTALL)


def fields(record: dict[str, Any]) -> list[str]:
    payload = record.get("payload") or {}
    values = [
        record.get("title"),
        record.get("kind"),
        record.get("channel"),
        record.get("owner"),
        record.get("folder") or payload.get("folder"),
        payload.get("summary"),
    ]
    for item in payload.get("files") or []:
        values.append(item.get("name"))
        folder = payload.get("folder") or record.get("folder")
        if folder and item.get("name"):
            values.append(f"{folder}/{item['name']}")
    return [str(v).casefold() for v in values if v]


def matches(compiled: re.Pattern[str], record: dict[str, Any]) -> bool:
    return any(compiled.search(value) for value in fields(record))
