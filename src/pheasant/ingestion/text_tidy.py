from __future__ import annotations

import re


class PagedText(str):
    page_lines: tuple[int | None, ...] = ()


def paged_text(pages: list[str]) -> str:
    text = _tidy("\n\n".join(pages))
    starts: list[int | None] = []
    cursor = 0
    line = 1
    for page in pages:
        piece = _tidy(page)
        if not piece:
            starts.append(None)
            continue
        found = text.find(piece, cursor)
        if found < 0 or text[cursor:found].strip():
            return text
        line += text.count("\n", cursor, found)
        starts.append(line)
        line += piece.count("\n")
        cursor = found + len(piece)
    if not any(start is not None for start in starts):
        return text
    out = PagedText(text)
    out.page_lines = tuple(starts)
    return out


def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


_INLINE_DATA = re.compile(
    r"(data:[\w.+-]+/[\w.+-]+)(?:;[\w.+-]+=[\w.+-]+)*;base64,[A-Za-z0-9+/=_-]{200,}",
    re.ASCII | re.IGNORECASE,
)


def without_inline_data(text: str) -> str:
    if ";base64," not in text and ";BASE64," not in text:
        return text
    return _INLINE_DATA.sub(r"\1", text)
