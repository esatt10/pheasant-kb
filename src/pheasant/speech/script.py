from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from pheasant.drafts.document import split_sentences

CITED = re.compile(r"\s*\[(\d+(?:\s*,\s*\d+)*)\]")
FIGURE = re.compile(r"\s*\[(?:fig:\d+|\+)\]")
FORMULA = re.compile(r"\$\$.+?\$\$|\\\[.+?\\\]|\\\(.+?\\\)|\$(?=\S)[^$\n]*[\\^_=][^$\n]*\$", re.S)
ADDRESS = re.compile(r"https?://(?:www\.)?([^/\s)]+)[^\s)]*")
LETTER = re.compile(r"[^\W_]", re.UNICODE)
NARROW, FEW_ROWS, LONGEST = 3, 12, 1_500


@dataclass(frozen=True)
class Part:
    spoken: str
    shown: str
    cites: tuple[int, ...] = ()


def _inline(token: Any) -> str:
    said = []
    for child in token.children or ():
        if child.type in ("text", "code_inline"):
            said.append(child.content)
        elif child.type in ("softbreak", "hardbreak"):
            said.append(" ")
        elif child.type == "image":
            said.append(f"Picture: {child.content}." if child.content else "")
    return "".join(said)


def _parts(text: str) -> Iterator[Part]:
    for sentence in split_sentences(" ".join(text.split())):
        cites = tuple(
            dict.fromkeys(int(n) for hit in CITED.findall(sentence) for n in hit.split(","))
        )
        shown = FIGURE.sub("", CITED.sub("", sentence)).strip()
        if not LETTER.search(shown):
            continue
        spoken = ADDRESS.sub(r"\1", FORMULA.sub("a formula", shown))
        for start in range(0, len(spoken), LONGEST):
            yield Part(spoken[start : start + LONGEST].strip(), shown, cites)


def _count(number: int, name: str) -> str:
    return f"{number} {name}{'' if number == 1 else 's'}"


def _table(rows: list[list[str]]) -> Iterator[Part]:
    if not rows:
        return
    head, body = rows[0], rows[1:]
    if len(head) > NARROW or len(body) > FEW_ROWS:
        yield Part(
            f"There is a table here with {_count(len(head), 'column')} and "
            f"{_count(len(body), 'row')}.",
            "",
        )
        return
    for row in body:
        pairs = [f"{name}: {cell}" for name, cell in zip(head, row, strict=False) if cell.strip()]
        said = "; ".join(CITED.sub("", pair) for pair in pairs)
        cites = tuple(int(n) for hit in CITED.findall(" ".join(row)) for n in hit.split(","))
        if said:
            yield Part(f"{said}.", CITED.sub("", " ".join(row)), cites)


def parts(markdown: str) -> list[Part]:
    from markdown_it import MarkdownIt

    found: list[Part] = []
    rows: list[list[str]] | None = None
    for token in MarkdownIt("commonmark").enable("table").parse(markdown or ""):
        if token.type in ("fence", "code_block"):
            what = "a diagram" if token.info.strip().startswith("mermaid") else "a code example"
            found.append(Part(f"There is {what} here.", ""))
        elif token.type == "table_open":
            rows = []
        elif token.type == "tr_open" and rows is not None:
            rows.append([])
        elif token.type == "table_close":
            found += _table(rows or [])
            rows = None
        elif token.type == "inline":
            if rows is not None:
                rows[-1].append(_inline(token))
            else:
                found += _parts(_inline(token))
    return found
