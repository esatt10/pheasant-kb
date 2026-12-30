from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from pheasant.ingestion.chunking import TextChunk, chunk_text
from pheasant.media.captions import Said, clock, said_from
from pheasant.media.moments import Moment
from pheasant.media.speech import SPEAKERS_MISSING, SPEAKERS_RESTART
from pheasant.media.vision import Seen

LONGEST_CHUNK = 6000

NOTES = {
    SPEAKERS_MISSING: "Speakers could not be told apart.",
    SPEAKERS_RESTART: "The recording was heard in parts, so speaker numbers start again in each.",
    "no_speech_service": "The sound was not read, because no speech service is set up.",
    "no_vision": "The picture was not read, because no picture model is set up.",
    "no_sound": "It has no sound.",
    "no_picture": "It has no picture.",
    "captions": "The words come from its own captions.",
    "ask_sponsors": "More than a quarter looks like an ad, so nothing is skipped until you say so.",
}


def spoken(rows: Sequence[dict[str, Any]]) -> str:
    out, speaker = [], None
    for row in rows:
        if row.get("speaker") and row["speaker"] != speaker:
            speaker = row["speaker"]
            out.append(f"{speaker}: {row['text']}")
        else:
            out.append(str(row["text"]))
    lines, held = [], ""
    for line in out:
        if held and not line.startswith("Speaker ") and ": " not in line[:44]:
            held += f" {line}"
        else:
            if held:
                lines.append(held)
            held = line
    return "\n".join([*lines, held] if held else lines)


def divide(rows: Sequence[Said], moments: Sequence[Moment]) -> list[list[Said]]:
    out: list[list[Said]] = [[] for _ in moments]
    ends = [m.end_ms for m in moments]
    at = 0
    for row in rows:
        middle = (row.start_ms + row.end_ms) // 2
        while at < len(ends) - 1 and middle >= ends[at]:
            at += 1
        while at > 0 and middle < moments[at].start_ms:
            at -= 1
        crossing = row.words and row.end_ms > ends[at] and at < len(ends) - 1
        if not crossing:
            out[at].append(row)
            continue
        place = at
        held: list[tuple[int, int, str]] = []
        for word in row.words:
            while place < len(ends) - 1 and word[0] >= ends[place]:
                if held:
                    out[place].append(_of(held, row.speaker))
                    held = []
                place += 1
            held.append(word)
        if held:
            out[place].append(_of(held, row.speaker))
    return out


def _of(words: list[tuple[int, int, str]], speaker: str | None) -> Said:
    return Said(words[0][0], words[-1][1], " ".join(w for _, _, w in words), speaker, tuple(words))


def moment_text(unit: dict[str, Any]) -> str:
    parts = []
    if unit.get("said"):
        parts.append(f"Said: {spoken(unit['said'])}")
    if unit.get("shown"):
        parts.append(f"On screen: {unit['shown']}")
    if unit.get("seen"):
        parts.append(f"Picture: {unit['seen']}")
    return "\n".join(parts)


def span(unit: dict[str, Any]) -> str:
    return f"{clock(unit['start_ms'])} to {clock(unit['end_ms'])}"


def recording(
    name: str, record: dict[str, Any], first: int = 0
) -> tuple[list[TextChunk], list[dict[str, Any]]]:
    kind = record["kind"]
    title = record.get("title") or name
    about = [
        f"{title} ({'video' if kind == 'video' else 'audio'}, {clock(record['duration_ms'])})."
    ]
    voices = record.get("speakers") or 0
    if voices:
        about.append(f"{voices} speaker{'s' if voices != 1 else ''}.")
    if record.get("service"):
        about.append(f"Words from {record['service']}.")
    about += [NOTES[note] for note in record.get("notes") or () if note in NOTES]
    chunks = [TextChunk(first, " ".join(about), 1, 1, title)]
    places: list[dict[str, Any]] = [
        {
            "kind": "recording",
            "media": kind,
            "start_ms": 0,
            "end_ms": record["duration_ms"],
            "about": True,
            "still": next((u.get("still") for u in record["units"] if u.get("still")), None),
        }
    ]
    for unit in record["units"]:
        text = moment_text(unit)
        if not text:
            continue
        chunks.append(TextChunk(first + len(chunks), text[:LONGEST_CHUNK], 1, 1, span(unit)))
        places.append(
            {
                "kind": "moment",
                "media": kind,
                **{
                    key: unit[key]
                    for key in ("n", "start_ms", "end_ms", "still", "regions", "sponsor")
                    if unit.get(key) not in (None, [], ())
                },
                "said": unit.get("said") or [],
                "shown": unit.get("shown") or "",
                "seen": unit.get("seen") or "",
                "service": record.get("service"),
                "label": record.get("label"),
            }
        )
    return chunks, [{k: v for k, v in place.items() if v is not None} for place in places]


def picture_text(seen: Seen, name: str = "") -> str:
    parts = [name] if name else []
    if seen.text:
        parts.append(f"Text in the picture: {seen.text}")
    if seen.description:
        parts.append(f"Picture: {seen.description}")
    return "\n".join(parts)


def picture(
    name: str, units: Sequence[dict[str, Any]], authored: str | None = None
) -> tuple[list[TextChunk], list[dict[str, Any]]]:
    chunks: list[TextChunk] = []
    places: list[dict[str, Any]] = []
    many = len(units) > 1
    for unit in units:
        seen = Seen(unit.get("shown") or "", unit.get("seen") or "")
        words = authored if authored and not chunks else picture_text(seen, name)
        page = int(unit.get("page") or 1)
        heading = f"{name}, page {page}" if many else name
        for piece in chunk_text(words or name, max_chars=LONGEST_CHUNK, overlap_chars=0):
            chunks.append(
                TextChunk(
                    len(chunks),
                    piece.text,
                    1,
                    1,
                    heading,
                    page if many else None,
                    page if many else None,
                )
            )
            places.append(
                {
                    "kind": "page" if many else "picture",
                    **({"page": page} if many else {}),
                    "still": unit.get("still"),
                    "regions": unit.get("regions") or [],
                    "shown": seen.text,
                    "seen": seen.description,
                }
            )
    return chunks, places


def pages(
    base: Sequence[TextChunk], units: Sequence[dict[str, Any]], word: str = "Page"
) -> tuple[list[TextChunk], list[dict[str, Any] | None]]:
    chunks = [replace(chunk, index=n) for n, chunk in enumerate(base)]
    stills = {int(u["page"]): u["still"] for u in units if u.get("still") and not u.get("slot")}
    places: list[dict[str, Any] | None] = []
    for chunk in chunks:
        inside = [
            page
            for page in range(chunk.page_start or 0, (chunk.page_end or chunk.page_start or 0) + 1)
            if page in stills
        ]
        places.append(
            {"kind": "page", "page": inside[0], "pages": inside, "still": stills[inside[0]]}
            if inside
            else None
        )
    covered = {page for place in places if place for page in place["pages"]}
    for unit in units:
        seen = Seen(unit.get("shown") or "", unit.get("seen") or "")
        page = int(unit["page"])
        if not seen.text and not seen.description:
            if unit.get("still") and page not in covered:
                chunks.append(TextChunk(len(chunks), f"{word} {page}", 1, 1, None, page, page))
                places.append({"kind": "page", "page": page, "still": unit["still"]})
            continue
        slot = unit.get("slot")
        heading = f"{word} {page}" + (f", picture {slot}" if slot else "")
        for piece in chunk_text(picture_text(seen, heading), LONGEST_CHUNK, 0):
            chunks.append(TextChunk(len(chunks), piece.text, 1, 1, heading, page, page))
            places.append(
                {
                    "kind": "page" if word == "Page" else "slide",
                    "page": page,
                    "still": unit.get("still"),
                    "regions": unit.get("regions") or [],
                    "shown": seen.text,
                    "seen": seen.description,
                    **({"slide_still": unit["slide_still"]} if unit.get("slide_still") else {}),
                }
            )
    return chunks, places


def said_rows(rows: Sequence[Said]) -> list[dict[str, Any]]:
    return [{k: v for k, v in row.as_dict().items() if k != "words"} for row in rows]


def rows_from(payload: Sequence[dict[str, Any]]) -> list[Said]:
    return [said_from(row) for row in payload]
