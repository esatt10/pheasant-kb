from __future__ import annotations

import re
import secrets
from pathlib import PurePosixPath
from typing import Any

from pheasant.security import content_guard, egress

MAX_PASSAGES = 8
MAX_CHARS = 500
MAX_TITLE = 160
TICKET = re.compile(r"^cite_[a-z0-9]{4,16}_[0-9a-f]{16}$")
FIELDS = (
    "knowledge_base",
    "origin",
    "trust",
    "title",
    "heading",
    "text",
    "as_of",
    "cite",
    "link",
)
_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)|!\[\[([^\]]*)\]\]|<img\b[^>]*>", re.I)
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)|\[\[([^\]|]*\|)?([^\]]*)\]\]")
_TAG = re.compile(r"</?[a-zA-Z][^>]{0,400}>")


def plain(text: str) -> str:
    text = _IMAGE.sub(lambda m: m.group(1) or "", text or "")
    text = _LINK.sub(lambda m: m.group(1) or m.group(3) or "", text)
    return _TAG.sub(" ", text)


def masked(text: str) -> str:
    scanner = content_guard.Scanner(content_guard.Policy(enabled=True), salt="served")
    return scanner.mask_text(text)[0]


def excerpt(text: str, question: str, size: int = MAX_CHARS) -> str:
    text = " ".join(text.split())
    if len(text) <= size:
        return text
    wanted = egress.words(question) - egress.COMMON
    starts = [0, *(m.end() for m in re.finditer(r"[.!?:;]\s+", text))]
    room = size - 6
    best, best_score = 0, -1
    for start in starts:
        if start and start + room // 2 > len(text):
            break
        score = len(wanted & egress.words(text[start : start + room]))
        if score > best_score:
            best, best_score = start, score
    piece = text[best : best + room]
    if best + room < len(text):
        piece = piece.rsplit(" ", 1)[0] + " ..."
    return piece


def heading_of(chunk: dict[str, Any]) -> str | None:
    parts = [p.strip() for p in re.split(r"\s*(?:>|\x1f)\s*", str(chunk.get("heading_path") or ""))]
    parts = [p for p in parts if p]
    return masked(plain(parts[-1]))[:MAX_TITLE].strip() if parts else None


def title_of(chunk: dict[str, Any]) -> str:
    name = PurePosixPath(str(chunk.get("relative_path") or "").replace("\\", "/")).stem
    return masked(re.sub(r"[_\s]+", " ", name))[:MAX_TITLE].strip() or "Untitled"


def passage(
    name: str, chunk: dict[str, Any], cite: str, question: str, part: str | None = None
) -> dict[str, Any]:
    record = {
        "knowledge_base": name,
        "origin": "served",
        "trust": "external",
        "title": title_of(chunk),
        "heading": heading_of(chunk),
        "text": excerpt(masked(plain(str(chunk.get("text") or ""))), question),
        "as_of": str(chunk.get("last_indexed_at") or "")[:10] or None,
        "cite": cite,
        "link": None,
    }
    if part:
        record["part"] = part
    return record


def ticket_prefix(grant_id: str) -> str:
    return f"cite_{re.sub(r'[^a-z0-9]', '', grant_id.lower())[:8]}_"


def tickets(state: Any, grant_id: str, chunk_ids: list[str], now: str) -> dict[str, str]:
    if not chunk_ids:
        return {}
    prefix = ticket_prefix(grant_id)
    clause, params = state.dialect.in_clause("chunk_id", chunk_ids)
    sql = f"SELECT ticket, chunk_id FROM served_tickets WHERE grant_id=? AND {clause}"
    held = {str(r["chunk_id"]): str(r["ticket"]) for r in state.rows(sql, (grant_id, *params))}
    new = [c for c in chunk_ids if c not in held]
    if new:
        with state.conn:
            state.conn.executemany(
                "INSERT INTO served_tickets(ticket, grant_id, chunk_id, created_at) "
                "VALUES(?,?,?,?) ON CONFLICT(grant_id, chunk_id) DO NOTHING",
                [(f"{prefix}{secrets.token_hex(8)}", grant_id, c, now) for c in new],
            )
        found = state.rows(sql, (grant_id, *params))
        held = {str(r["chunk_id"]): str(r["ticket"]) for r in found}
    return held
