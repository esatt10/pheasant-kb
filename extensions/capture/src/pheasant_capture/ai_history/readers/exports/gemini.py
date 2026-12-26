from __future__ import annotations

import re
from html import unescape
from typing import Any

from pheasant_capture.ai_history.model import SESSION_GAP, Batch, Group, Turn, digest
from pheasant_capture.ai_history.readers.exports.files import Export
from pheasant_capture.trail import _when

PRODUCT = "gemini"
READER = "gemini-takeout/1"
FILES = r"(^|/)(my ?activity|myactivity)\.json$"
GEMS = r"(^|/)gems?[^/]*\.json$"
ENTRY = {
    "header",
    "title",
    "titleUrl",
    "subtitles",
    "time",
    "products",
    "activityControls",
    "description",
    "details",
    "safeHtmlItem",
    "attachedFiles",
    "imageFile",
    "audioFiles",
    "locationInfos",
    "userInteractions",
}
ASKED = re.compile(r"^(?:Prompted|Said|Asked|Used)\s+", re.IGNORECASE)
OTHER = ("Created", "Gave feedback", "Selected", "Canceled", "Viewed", "Visited", "Deleted")
TAG = re.compile(r"<(?:br|/p|/li|/h[1-6]|/tr|/pre)[^>]*>", re.IGNORECASE)
ANY = re.compile(r"<[^>]+>")


def finds(export: Export) -> bool:
    for member in export.named(FILES):
        held = export.json(member)
        if isinstance(held, list) and any(_gemini(e) for e in held[:200]):
            return True
    return False


def _gemini(entry: Any) -> bool:
    return isinstance(entry, dict) and (
        "gemini" in str(entry.get("header") or "").lower()
        or any("gemini" in str(p).lower() for p in entry.get("products") or [])
    )


def plain(html: str) -> str:
    text = unescape(ANY.sub("", TAG.sub("\n", html)))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(line.strip() for line in text.splitlines())).strip()


def reply_of(entry: dict[str, Any]) -> str:
    items = entry.get("safeHtmlItem")
    items = items if isinstance(items, list) else []
    return "\n\n".join(plain(str(i.get("html") or "")) for i in items if isinstance(i, dict))


def gem_of(entry: dict[str, Any]) -> Group:
    for item in entry.get("subtitles") or []:
        name = str((item or {}).get("name") or "") if isinstance(item, dict) else ""
        if name.lower().startswith("gem:"):
            name = name.split(":", 1)[1].strip()
            return Group("gem", name.lower(), name)
    return Group()


def read(batch: Batch, export: Export) -> None:
    entries = []
    for entry in export.lists(export.named(FILES)):
        if not isinstance(entry, dict):
            batch.count({"entry that isn't an object": 1}, ())
        elif _gemini(entry):
            batch.count(entry, ENTRY)
            title = str(entry.get("title") or "").strip()
            if title.startswith(OTHER) and not ASKED.match(title):
                continue
            if not title or not entry.get("time"):
                batch.count({"entry without a prompt or time": 1}, ())
                continue
            entries.append((_when(entry["time"], 0.0), ASKED.sub("", title), entry))
    entries.sort(key=lambda e: e[0])
    last, native = 0.0, ""
    for at, asked, entry in entries:
        if not native or at - last > SESSION_GAP:
            native = f"guess:{digest(at, asked)[:24]}"
        last = at
        held = batch.conversation(native)
        held.guessed = True
        gem = gem_of(entry)
        if gem.native_id:
            held.group = gem
        key = f"{at}:{digest(asked)[:16]}"
        held.turns.append(
            Turn(key=f"asked:{key}", voice="you", text=asked, at=at, exchange=key, native_id=key)
        )
        said = reply_of(entry)
        if said:
            held.turns.append(
                Turn(
                    key=f"replied:{key}",
                    voice="assistant",
                    text=said,
                    at=at + 0.001,
                    exchange=key,
                    native_id=key,
                )
            )
