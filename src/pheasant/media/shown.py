from __future__ import annotations

import base64
import re
from typing import Any

from pheasant.media.library import library

MOST_BYTES = 6 << 20
PAGE_STILL = re.compile(r"page-(\d+)")


class Illustrated(str):
    stills: tuple[tuple[int, str, str], ...]

    def __new__(cls, text: str, stills: Any = ()) -> Illustrated:
        held = super().__new__(cls, text)
        held.stills = tuple(stills)
        return held

    def __add__(self, more: str) -> Illustrated:
        return Illustrated(str(self) + str(more), self.stills)

    def __radd__(self, before: str) -> Illustrated:
        return Illustrated(str(before) + str(self), self.stills)


def illustrate(text: str, citations: list[dict[str, Any]]) -> str:
    wanted: list[tuple[int, str, str]] = []
    for citation in citations:
        place = citation.get("place") or {}
        content, still = place.get("content_id"), place.get("still")
        if not content or not still:
            continue
        index = int(citation["index"])
        wanted.append((index, str(content), str(still)))
        if PAGE_STILL.fullmatch(str(still)):
            pages = place.get("pages") or []
            wanted += [(index, str(content), f"page-{int(page):05d}") for page in pages]
    stills, seen = [], set()
    for index, content, still in wanted:
        if (content, still) not in seen:
            seen.add((content, still))
            stills.append((index, content, still))
    return Illustrated(text, stills) if stills else text


def pictures(config: Any, prompt: Any) -> list[tuple[str, str]]:
    stills = getattr(prompt, "stills", ())
    if config is None or not stills:
        return []
    found: list[tuple[str, str]] = []
    room = MOST_BYTES
    for index, content, still in stills:
        if len(found) >= config.ingestion.media.answer_stills:
            break
        try:
            path = library(config).find(content, still)
        except ValueError:
            continue
        if path is None or path.stat().st_size > room:
            continue
        room -= path.stat().st_size
        page = PAGE_STILL.fullmatch(still)
        where = f"[{index}], page {int(page[1])}," if page else f"[{index}]"
        found.append((where, base64.b64encode(path.read_bytes()).decode("ascii")))
    return found


def read_by_eye(citations: list[dict[str, Any]]) -> bool:
    return any(
        place.get("still") and not place.get("seen") and not place.get("shown")
        for citation in citations
        if citation.get("used") and (place := citation.get("place") or {})
    )


def label(where: str) -> str:
    return f"The picture passage {where} was read from:"


def openai_content(prompt: str, held: list[tuple[str, str]]) -> Any:
    if not held:
        return str(prompt)
    parts: list[dict[str, Any]] = [{"type": "text", "text": str(prompt)}]
    for where, data in held:
        parts.append({"type": "text", "text": label(where)})
        parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{data}", "detail": "low"},
            }
        )
    return parts


def anthropic_content(prompt: str, held: list[tuple[str, str]]) -> Any:
    if not held:
        return str(prompt)
    parts: list[dict[str, Any]] = []
    for where, data in held:
        parts.append({"type": "text", "text": label(where)})
        source = {"type": "base64", "media_type": "image/jpeg", "data": data}
        parts.append({"type": "image", "source": source})
    return [*parts, {"type": "text", "text": str(prompt)}]


INLINE = re.compile(r"[A-Za-z0-9+/=]{4000,}")
A_PICTURE_BYTES = 6000


def billed_bytes(body: str) -> int:
    if "base64" not in body:
        return len(body.encode("utf-8"))
    bare, count = INLINE.subn("", body)
    return len(bare.encode("utf-8")) + count * A_PICTURE_BYTES
