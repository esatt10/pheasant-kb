from __future__ import annotations

import html
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Any

_CLOCK = r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?"
_SPAN = re.compile(rf"^\s*{_CLOCK}\s*-->\s*{_CLOCK}")
_VOICE = re.compile(r"<v(?:\.[^\s>]*)?\s+([^>]+)>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]{0,200}>|\{\\[^}]{0,80}\}")
_NAMED = re.compile(r"^([A-Z][\w .'-]{0,40}|Speaker \d+):\s+(\S.*)$", re.DOTALL)
_STAMPED = re.compile(rf"^\s*[\[(]?{_CLOCK}[\])]?\s*[-–—:]?\s*(.*)$")


@dataclass(frozen=True)
class Said:
    start_ms: int
    end_ms: int
    text: str
    speaker: str | None = None
    words: tuple[tuple[int, int, str], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {key: value for key, value in asdict(self).items() if value not in (None, ())}


def said_from(row: dict[str, Any]) -> Said:
    return Said(
        int(row["start_ms"]),
        int(row["end_ms"]),
        str(row["text"]),
        row.get("speaker"),
        tuple((int(a), int(b), str(w)) for a, b, w in row.get("words") or ()),
    )


def _ms(hours: str | None, minutes: str, seconds: str, part: str | None) -> int:
    fraction = int((part or "0").ljust(3, "0"))
    return ((int(hours or 0) * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + fraction


def _clean(text: str) -> str:
    return " ".join(html.unescape(_TAG.sub("", text)).split())


def _rolled(rows: list[Said]) -> list[Said]:
    kept: list[Said] = []
    for row in rows:
        before = kept[-1] if kept else None
        if before and before.speaker == row.speaker and row.start_ms <= before.end_ms + 50:
            if row.text == before.text:
                kept[-1] = Said(
                    before.start_ms, max(before.end_ms, row.end_ms), row.text, row.speaker
                )
                continue
            if row.text.startswith(before.text + " "):
                more = row.text[len(before.text) + 1 :]
                row = Said(row.start_ms, row.end_ms, more, row.speaker)
        kept.append(row)
    return kept


def cues(text: str) -> list[Said]:
    rows: list[Said] = []
    for block in re.split(r"\n\s*\n", text.replace("\ufeff", "").replace("\r\n", "\n")):
        lines = [line for line in block.split("\n") if line.strip()]
        at = next((n for n, line in enumerate(lines[:3]) if "-->" in line), None)
        if at is None:
            continue
        found = _SPAN.match(lines[at])
        if not found:
            continue
        parts = found.groups()
        start, end = _ms(*parts[:4]), _ms(*parts[4:])
        body = "\n".join(lines[at + 1 :])
        voice = _VOICE.search(body)
        words = _clean(body)
        speaker = _clean(voice.group(1)) if voice else None
        if speaker is None and (named := _NAMED.match(words)):
            speaker, words = named.group(1), " ".join(named.group(2).split())
        if words and end >= start:
            rows.append(Said(start, max(end, start + 1), words, speaker))
    rows.sort(key=lambda row: (row.start_ms, row.end_ms))
    return _rolled(rows)


def stamped(text: str, duration_ms: int) -> list[Said]:
    rows: list[tuple[int, list[str]]] = []
    loose: list[str] = []
    for line in text.replace("\ufeff", "").splitlines():
        found = _STAMPED.match(line)
        if found:
            rows.append((_ms(*found.groups()[:4]), [found.group(5)]))
        elif line.strip():
            (rows[-1][1] if rows else loose).append(line.strip())
    if not rows:
        return spread(" ".join(" ".join(text.split()).split()), duration_ms)
    said = []
    for number, (start, parts) in enumerate(rows):
        end = rows[number + 1][0] if number + 1 < len(rows) else max(duration_ms, start + 1)
        words = " ".join(" ".join(parts).split())
        speaker = None
        if named := _NAMED.match(words):
            speaker, words = named.group(1), named.group(2)
        if words:
            said.append(Said(start, max(end, start + 1), words, speaker))
    if loose:
        said.insert(0, Said(0, max(1, rows[0][0]), " ".join(loose)))
    return said


def sentences(text: str) -> list[str]:
    return [part for part in re.split(r"(?<=[.!?。！？])\s+", text.strip()) if part]


def spread(text: str, duration_ms: int) -> list[Said]:
    parts = sentences(text)
    total = sum(len(part) for part in parts)
    if not total:
        return []
    rows, at = [], 0.0
    for part in parts:
        length = max(duration_ms, 1) * len(part) / total
        rows.append(Said(int(at), max(int(at) + 1, int(at + length)), part))
        at += length
    return rows


def parse(name: str, text: str, duration_ms: int) -> list[Said]:
    if "-->" in text[:4000] or name.lower().endswith((".vtt", ".srt")):
        return cues(text)
    return stamped(text, duration_ms)


def clock(ms: int) -> str:
    seconds = max(0, int(ms)) // 1000
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def _vtt_clock(ms: int) -> str:
    seconds, part = divmod(max(0, int(ms)), 1000)
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}.{part:03d}"


def to_vtt(rows: Iterable[Said]) -> str:
    out = ["WEBVTT", ""]
    for row in rows:
        out.append(f"{_vtt_clock(row.start_ms)} --> {_vtt_clock(row.end_ms)}")
        text = html.escape(row.text, quote=False)
        out.append(f"<v {html.escape(row.speaker)}>{text}" if row.speaker else text)
        out.append("")
    return "\n".join(out)
