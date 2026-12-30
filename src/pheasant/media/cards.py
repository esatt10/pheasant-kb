from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

from pheasant.ingestion.chunking import TextChunk
from pheasant.media import captions
from pheasant.media.captions import clock
from pheasant.media.records import LONGEST_CHUNK

WINDOW_MS = 60_000
GOOGLE = "Google's notes"


def safe_name(title: str, url: str) -> str:
    said = re.sub(r"[^\w .,()'&+-]+", " ", title or urlsplit(url).path.rsplit("/", 1)[-1])
    return " ".join(said.split()).strip(". ")[:90] or "video"


def text(row: dict[str, Any], notes: Sequence[dict[str, Any]], pages: Sequence[dict]) -> str:
    title = row.get("title") or row["url"]
    lines = [f"# {title}", ""]
    about = f"A video on {row['site']}"
    if row.get("channel"):
        about += f" by {row['channel']}"
    if row.get("duration_ms"):
        about += f", {clock(row['duration_ms'])} long"
    lines += [f"{about}.", "", f"Link: {row['url']}"]
    if not row.get("captions"):
        lines += ["", "Only its details and the notes below are kept. The video was not read."]
    for page in pages:
        lines += [
            "",
            f"It is shown on the page [{page['page_title'] or page['page_url']}]"
            f"({page['page_url']}).",
        ]
    for note in notes:
        by = f" ({note['noted_by']})" if note.get("noted_by") else ""
        lines += ["", f"At {clock(note['at_ms'])}{by}: {note['text']}"]
    return "\n".join(lines).rstrip() + "\n"


def build(
    row: dict[str, Any],
    notes: Sequence[dict[str, Any]],
    pages: Sequence[dict[str, Any]],
    at: Any,
) -> tuple[list[TextChunk], list[dict[str, Any]]]:
    title = row.get("title") or row["url"]
    length = int(row.get("duration_ms") or 0)
    chunks = [TextChunk(0, text(row, (), pages)[:LONGEST_CHUNK], 1, 1, title)]
    places: list[dict[str, Any]] = [
        {
            "kind": "recording",
            "media": "video",
            "start_ms": 0,
            "end_ms": length,
            "about": True,
            "link": row["url"],
        }
    ]

    def moment(start: int, end: int, words: str, **more: Any) -> None:
        heading = f"{clock(start)} to {clock(end)}"
        chunks.append(TextChunk(len(chunks), words[:LONGEST_CHUNK], 1, 1, heading))
        places.append(
            {
                "kind": "moment",
                "media": "video",
                "start_ms": start,
                "end_ms": end,
                "link": at(start),
                **more,
            }
        )

    if row.get("captions"):
        held: list[Any] = []
        for one in [*captions.cues(row["captions"]), None]:
            if held and (one is None or one.end_ms - held[0].start_ms > WINDOW_MS):
                words = " ".join(said.text for said in held)
                said_rows = [
                    {"start_ms": s.start_ms, "end_ms": s.end_ms, "text": s.text} for s in held
                ]
                moment(
                    held[0].start_ms,
                    held[-1].end_ms,
                    f"{title}\nSaid: {words}",
                    said=said_rows,
                    service=row.get("words_by"),
                )
                held = []
            if one is not None:
                held.append(one)
    for note in notes:
        google = note.get("noted_by") == GOOGLE
        by = GOOGLE if google else f"Note by {note.get('noted_by') or 'a person'}"
        start = int(note["at_ms"])
        moment(
            start,
            max(start + 1000, min(start + 30_000, length or start + 30_000)),
            f"{title}\n{by} at {clock(start)}: {note['text']}",
            label=by,
        )
    return chunks, places
