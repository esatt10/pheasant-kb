from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import Any

from pheasant.ingestion.chunking import TextChunk
from pheasant.ingestion.pipeline import ParsedArtifact
from pheasant.ingestion.taxonomy import Ordinal, SectionHeading
from pheasant.packs.faults import Refused

MAX_PATH = 4096
MAX_HEADINGS = 20_000


def safe_path(value: Any) -> str:
    text = str(value or "")
    parts = PurePosixPath(text).parts
    if (
        not text
        or len(text) > MAX_PATH
        or "\0" in text
        or text.startswith(("/", "\\"))
        or ".." in parts
        or (len(text) > 1 and text[1] == ":" and text[0].isalpha())
    ):
        raise Refused(f"a document has an unusable path ({text[:80]!r})")
    return text


def heading_dict(attrs: dict[str, Any]) -> dict[str, Any]:
    ordinal = None
    if attrs.get("ordinal_parts"):
        ordinal = {
            "parts": list(attrs["ordinal_parts"]),
            "series": attrs.get("ordinal_series") or "",
            "suffix": attrs.get("ordinal_suffix") or "",
            "relative": bool(attrs.get("ordinal_relative")),
        }
    return {
        "line": attrs.get("start_line"),
        "level": attrs.get("level"),
        "pattern_level": attrs.get("pattern_level") or 0,
        "number": attrs.get("number"),
        "title": attrs.get("title") or "",
        "kind": attrs.get("kind") or "",
        "path": attrs.get("heading_path") or "",
        "page": attrs.get("page"),
        "ordinal": ordinal,
    }


def _heading(held: dict[str, Any]) -> SectionHeading:
    ordinal = held.get("ordinal")
    return SectionHeading(
        line=int(held["line"]),
        level=int(held["level"]),
        number=held.get("number"),
        title=str(held.get("title") or ""),
        kind=str(held.get("kind") or ""),
        path=str(held.get("path") or ""),
        pattern_level=int(held.get("pattern_level") or 0),
        ordinal=Ordinal(
            parts=tuple(int(part) for part in ordinal["parts"]),
            series=str(ordinal.get("series") or ""),
            raw=str(held.get("number") or ""),
            relative=bool(ordinal.get("relative")),
            suffix=str(ordinal.get("suffix") or ""),
        )
        if ordinal
        else None,
    )


def _page_lines(headings: list[dict[str, Any]]) -> list[int | None] | None:
    first: dict[int, int] = {}
    for held in headings:
        if held.get("page") and held.get("line") is not None:
            page, line = int(held["page"]), int(held["line"])
            if 0 < page <= 1_000_000:
                first[page] = min(line, first.get(page, line))
    if not first:
        return None
    return [first.get(page) for page in range(1, max(first) + 1)]


def to_parsed(
    source: str, document: dict[str, Any], chunks: Iterable[dict[str, Any]]
) -> ParsedArtifact:
    path = safe_path(document["path"])
    branch = document.get("git_branch")
    try:
        attributes = json.loads(document.get("attributes") or "{}")
        held = attributes.get("headings") or []
        if len(held) > MAX_HEADINGS:
            raise Refused(f"{path} lists too many headings")
        return ParsedArtifact(
            id=f"file:{source}:{path}:branch={branch or 'none'}",
            source_id=source,
            path=document.get("address") or path,
            relative_path=path,
            type=str(document["type"]),
            mime_type=document.get("mime_type"),
            size_bytes=int(document.get("size_bytes") or 0),
            sha256=str(document["sha256"]),
            mtime=str(document.get("mtime") or ""),
            git_branch=branch,
            git_commit=document.get("git_commit"),
            chunks=[
                TextChunk(
                    index=int(chunk["i"]),
                    text=str(chunk["text"]),
                    start_line=int(chunk.get("start_line") or 0),
                    end_line=int(chunk.get("end_line") or 0),
                    heading_path=chunk.get("heading_path"),
                    page_start=chunk.get("page_start"),
                    page_end=chunk.get("page_end"),
                )
                for chunk in chunks
            ],
            headings=[_heading(item) for item in held],
            chunk_plan=attributes.get("chunk_plan"),
            okf=attributes.get("okf"),
            page_lines=_page_lines(held),
        )
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise Refused(f"the record of {path} is malformed") from exc
