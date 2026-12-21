from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

from pheasant_capture.service import SOURCE

FUZZY_RATIO = 0.8
_SPACE = re.compile(r"\s+")


def _spaced(text: str) -> str:
    return _SPACE.sub(" ", str(text or "")).strip()


def _fold(text: str) -> str:
    return _spaced(text).lower()


def anchor(text: str, exact: str, prefix: str = "", suffix: str = "") -> tuple[str, str] | None:
    spaced = _spaced(text)
    body, mark = spaced.lower(), _fold(exact)
    if len(body) != len(spaced):
        spaced = body
    if not mark or not body:
        return None
    before, after = _fold(prefix), _fold(suffix)
    found = _exact(body, mark, before, after)
    if found is None:
        found = _between(body, mark, before, after)
    if found is None:
        found = _fuzzy(body, mark)
    if found is None:
        return None
    start, end = found
    return spaced[start:end], "exact" if body[start:end] == mark else "moved"


def _exact(body: str, mark: str, before: str, after: str) -> tuple[int, int] | None:
    starts = [m.start() for m in re.finditer(re.escape(mark), body)]
    if not starts:
        return None

    def agreement(start: int) -> int:
        score = 0
        if before and body[:start].rstrip().endswith(before[-40:].strip()):
            score += 1
        if after and body[start + len(mark) :].lstrip().startswith(after[:40].strip()):
            score += 1
        return score

    best = max(starts, key=lambda start: (agreement(start), -start))
    return best, best + len(mark)


def _between(body: str, mark: str, before: str, after: str) -> tuple[int, int] | None:
    if not before or not after:
        return None
    head = body.find(before[-40:].strip())
    if head < 0:
        return None
    start = head + len(before[-40:].strip())
    end = body.find(after[:40].strip(), start)
    if end < 0 or end - start > 2 * len(mark) + 80:
        return None
    span = body[start:end].strip()
    if not span or SequenceMatcher(None, span, mark).ratio() < 0.5:
        return None
    offset = body.find(span, start)
    return offset, offset + len(span)


def _fuzzy(body: str, mark: str) -> tuple[int, int] | None:
    width = len(mark)
    if width < 12 or len(body) > 200_000:
        return None
    step = max(1, width // 6)
    best, where = 0.0, None
    for start in range(0, max(1, len(body) - width + 1), step):
        for size in (width, int(width * 0.85), int(width * 1.15)):
            window = body[start : start + size]
            matcher = SequenceMatcher(None, window, mark, autojunk=False)
            if matcher.quick_ratio() < FUZZY_RATIO:
                continue
            ratio = matcher.ratio()
            if ratio > best:
                best, where = ratio, (start, start + len(window))
    if where is None or best < FUZZY_RATIO:
        return None
    return where


def _source_of(hit: dict[str, Any]) -> str:
    return str(hit.get("source_id") or (hit.get("provenance") or {}).get("source_id") or "")


def _is_capture_source(source: str) -> bool:
    return source == SOURCE or source.endswith(f"~{SOURCE}")


def _path_of(hit: dict[str, Any], source: str) -> str:
    path = str(hit.get("relative_path") or (hit.get("provenance") or {}).get("relative_path") or "")
    if path:
        return path
    prefix = f"chunk:{source}:"
    for key in ("chunk_id", "node_id", "id"):
        value = str(hit.get(key) or "")
        if value.startswith(prefix) and ":sha256=" in value:
            return value[len(prefix) :].rsplit(":sha256=", 1)[0]
    return ""


def _text_of(hit: dict[str, Any]) -> str:
    parts = [
        str(chunk.get("text_preview") or chunk.get("text") or "")
        for chunk in hit.get("chunks") or []
        if isinstance(chunk, dict)
    ]
    for key in ("snippet", "text", "summary"):
        if hit.get(key):
            parts.append(str(hit[key]))
    return "\n".join(parts)


def annotate(context: Any, hits: list[dict[str, Any]]) -> None:
    wanted: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        source = _source_of(hit)
        if not _is_capture_source(source):
            continue
        path = _path_of(hit, source)
        if path:
            wanted.setdefault((source, path), []).append(hit)
    if not wanted:
        return
    sources = sorted({source for source, _ in wanted})
    marks = ",".join("?" for _ in sources)
    rows = context.state.rows(
        "SELECT i.capture_id, i.source_id, i.relative_path, i.origin, i.url, i.note,"
        " i.captured_at, i.updated_at, h.seq, h.exact, h.prefix, h.suffix,"
        " h.note AS highlight_note"
        " FROM capture_items i LEFT JOIN capture_highlights h ON h.capture_id = i.capture_id"
        f" WHERE i.deleted_at IS NULL AND i.source_id IN ({marks})"
        " ORDER BY i.capture_id, h.seq",
        tuple(sources),
    )
    held: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        key = (str(row["source_id"]), str(row["relative_path"]))
        if key not in wanted:
            continue
        entry = held.setdefault(key, {"row": dict(row), "marks": []})
        if row.get("seq") is not None:
            entry["marks"].append(dict(row))
    for key, entry in held.items():
        row = entry["row"]
        capture = {
            "capture_id": row["capture_id"],
            "url": row["url"],
            "note": row["note"],
            "captured_at": row["captured_at"],
        }
        for hit in wanted[key]:
            hit["origin"] = row["origin"]
            hit["capture"] = dict(capture)
            matched = _matched(_text_of(hit), entry["marks"])
            if matched is not None:
                hit["highlight"] = matched


def _matched(text: str, marks: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not text.strip():
        return None
    for mark in marks:
        found = anchor(text, mark["exact"], mark.get("prefix") or "", mark.get("suffix") or "")
        if found is not None:
            return {
                "seq": int(mark["seq"]),
                "exact": mark["exact"],
                "note": mark.get("highlight_note") or "",
                "anchored": found[1],
            }
    return None
