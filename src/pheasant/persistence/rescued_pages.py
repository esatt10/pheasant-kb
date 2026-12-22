from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from pheasant.persistence import cache_key

TABLE = "rescued_pages"
_PRESENT: set[int] = set()


@dataclass(frozen=True)
class RescuedPage:
    url: str
    content: bytes
    mime_type: str
    sha256: str
    job_id: str
    rescued_by: str
    rescued_at: str


def present(state: Any) -> bool:
    key = cache_key.of(state)
    if key in _PRESENT:
        return True
    try:
        rows = state.rows("SELECT to_regclass(?) AS t", (TABLE,))
    except Exception:  # noqa: BLE001 - a store that cannot answer holds none
        return False
    if rows and rows[0]["t"]:
        _PRESENT.add(key)
        return True
    return False


def for_source(state: Any, source_id: str) -> dict[str, RescuedPage]:
    if not present(state):
        return {}
    rows = state.rows(
        "SELECT url, content, mime_type, sha256, job_id, rescued_by, rescued_at "
        "FROM rescued_pages WHERE source_id=?",
        (source_id,),
    )
    return {
        str(r["url"]): RescuedPage(
            url=str(r["url"]),
            content=str(r["content"] or "").encode("utf-8"),
            mime_type=str(r["mime_type"] or "text/html"),
            sha256=str(r["sha256"]),
            job_id=str(r["job_id"]),
            rescued_by=str(r["rescued_by"] or ""),
            rescued_at=str(r["rescued_at"] or ""),
        )
        for r in rows
    }


def put(
    state: Any,
    *,
    source_id: str,
    url: str,
    content: str,
    mime_type: str,
    job_id: str,
    job_pages: int,
    principal: str,
    rescued_by: str,
    rescued_at: str,
) -> str:
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    state.execute(
        "INSERT INTO rescued_pages(source_id, url, content, mime_type, sha256, job_id, "
        "job_pages, principal, rescued_by, rescued_at) VALUES(?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(source_id, url) DO UPDATE SET content=excluded.content, "
        "mime_type=excluded.mime_type, sha256=excluded.sha256, job_id=excluded.job_id, "
        "job_pages=excluded.job_pages, principal=excluded.principal, "
        "rescued_by=excluded.rescued_by, rescued_at=excluded.rescued_at",
        (
            source_id,
            url,
            content,
            mime_type,
            digest,
            job_id,
            job_pages,
            principal,
            rescued_by,
            rescued_at,
        ),
    )
    return digest


def summary(state: Any, source_id: str) -> dict[str, Any] | None:
    if not present(state):
        return None
    unread = _unread(state, source_id)
    rows = state.rows(
        "SELECT job_id, job_pages, rescued_by, rescued_at FROM rescued_pages "
        "WHERE source_id=? ORDER BY rescued_at DESC LIMIT 1",
        (source_id,),
    )
    if not rows:
        return unread
    latest = rows[0]
    count = state.rows(
        "SELECT COUNT(*) AS n FROM rescued_pages WHERE source_id=? AND job_id=?",
        (source_id, latest["job_id"]),
    )
    pages = int(count[0]["n"] or 0) if count else 0
    of = max(pages, int(latest["job_pages"] or 0))
    who = str(latest["rescued_by"] or "someone")
    at = str(latest["rescued_at"] or "")
    clock = at[11:16] if len(at) >= 16 else at
    return {
        "job_id": str(latest["job_id"]),
        "pages": pages,
        "of": of,
        "by": who,
        "at": at,
        "text": f"{pages} of {of} pages read by {who}'s browser at {clock}"
        + (f"; {unread['text']}" if unread else ""),
        **({"unread": unread["unread"]} if unread else {}),
    }


def _unread(state: Any, source_id: str) -> dict[str, Any] | None:
    rows = state.rows(
        "SELECT site, status, pages_json FROM browser_jobs WHERE source_id=?"
        " AND status IN ('open','dismissed','expired')",
        (source_id,),
    )
    if not rows:
        return None
    pages = {str(p["url"]): str(r["status"]) for r in rows for p in json.loads(r["pages_json"])}
    sites = {str(r["site"]) for r in rows}
    waiting = sum(1 for status in pages.values() if status == "open")
    count, on = len(pages), len(sites)
    return {
        "unread": {
            "pages": count,
            "sites": on,
            "waiting": waiting,
            "set_aside": count - waiting,
        },
        "text": f"{count} page{'' if count == 1 else 's'} on {on} site{'' if on == 1 else 's'} "
        "not readable by the region",
    }
