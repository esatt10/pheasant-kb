"""A live source's answer as search hits.

What a server returns is free-form: a list, or an object holding one under
``results``/``items``/``issues``/... Each item is read for an id, a title, a
link and some text by the names those usually go by, and anything else in it
is kept as JSON text so nothing a reader might need is dropped. The hit has the
shape of a text arm hit (``search/text_store._row_result``) so fusion, the
answer's passages and every surface treat it like one, plus ``origin: "live"``
and ``stored: false``.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any

LIST_FIELDS = ("results", "items", "issues", "nodes", "data", "documents", "hits", "records")
ID_FIELDS = ("id", "identifier", "key", "uuid", "uri", "url", "link")
TITLE_FIELDS = ("title", "name", "subject", "identifier", "key")
URL_FIELDS = ("url", "link", "href", "web_url", "webUrl", "uri")
TEXT_FIELDS = ("text", "content", "body", "description", "snippet", "summary", "excerpt")

#: Characters of one item kept as its passage.
ITEM_CHARS = 4000


def items_of(result: Any, field: str | None = None) -> list[Any]:
    """The list of results inside what a source returned."""

    if isinstance(result, list):
        return result
    if isinstance(result, dict):
        if field and isinstance(result.get(field), list):
            return result[field]
        for name in LIST_FIELDS:
            if isinstance(result.get(name), list):
                return result[name]
        nested = result.get("data")
        if isinstance(nested, dict):
            return items_of(nested, field)
        return [result] if result else []
    if isinstance(result, str) and result.strip():
        return [result]
    return []


def _first(item: dict, fields: tuple[str, ...]) -> str:
    for name in fields:
        value = item.get(name)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    return ""


def item_text(item: Any, field: str | None = None) -> str:
    """The readable text of one item, with its other fields as JSON after it."""

    if isinstance(item, str):
        return item[:ITEM_CHARS]
    if not isinstance(item, dict):
        return json.dumps(item, default=str)[:ITEM_CHARS]
    body = str(item.get(field) or "") if field else ""
    if not body:
        body = _first(item, TEXT_FIELDS)
    rest = {k: v for k, v in item.items() if k not in TEXT_FIELDS and k != field}
    extra = json.dumps(rest, default=str, ensure_ascii=False) if rest else ""
    text = "\n\n".join(part for part in (body, extra) if part)
    return text[:ITEM_CHARS]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "item"


def kept_path(item_id: str, title: str) -> str:
    """Where a kept item sits in its source: stable per id, readable by title."""

    digest = hashlib.sha256(item_id.encode()).hexdigest()[:8]
    return f"{_slug(title or item_id)}-{digest}.md"


def to_hit(source: str, item: Any, rank: int, *, content_field: str | None = None) -> dict:
    """One item as a search hit from ``source``."""

    record = item if isinstance(item, dict) else {}
    text = item_text(item, content_field)
    item_id = _first(record, ID_FIELDS) or hashlib.sha256(text.encode()).hexdigest()[:16]
    title = _first(record, TITLE_FIELDS) or (text.splitlines()[0][:120] if text else item_id)
    url = _first(record, URL_FIELDS)
    node_id = f"live:{source}:{item_id}"
    path = url or f"{source}/{item_id}"
    return {
        "rank": rank,
        "node_id": node_id,
        "chunk_id": node_id,
        "type": "live",
        "origin": "live",
        "stored": False,
        "item_id": item_id,
        "source_id": source,
        "source_name": source,
        "kept_path": kept_path(item_id, title or item_id),
        "title": title or item_id,
        "url": url or None,
        "path": path,
        "relative_path": item_id,
        # A live arm has no score of its own on a shared scale; fusion reads
        # the rank, and this keeps the server's order for anything that sorts.
        "score": 1.0 / (1 + rank),
        "reason": f"live: {source}",
        "summary": text[:240],
        "chunks": [
            {"chunk_id": node_id, "start_line": None, "end_line": None, "text_preview": text}
        ],
        "provenance": {
            "source_id": source,
            "path": path,
            "relative_path": item_id,
            "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"),
        },
    }


def to_hits(
    source: str,
    result: Any,
    limit: int,
    *,
    items_field: str | None = None,
    content_field: str | None = None,
) -> list[dict]:
    """Up to ``limit`` hits from what ``source`` returned, in the server's order."""

    return [
        to_hit(source, item, rank, content_field=content_field)
        for rank, item in enumerate(items_of(result, items_field)[: max(0, limit)])
    ]


def dedupe(live: list[dict], local: list[dict]) -> list[dict]:
    """``live`` less what the index already answered: a kept item is indexed
    under its source at ``relative_path``, so its stored copy wins."""

    held = {(hit.get("source_id"), hit.get("relative_path")) for hit in local}
    return [hit for hit in live if (hit.get("source_id"), hit.get("kept_path")) not in held]
