from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlencode

from pheasant.media import kinds
from pheasant.media.captions import clock
from pheasant.media.sponsors import asks_about_sponsors
from pheasant.persistence import media_tables as tables

logger = logging.getLogger(__name__)

ARM = "picture"
MANY = 3
MOST_BOXES = 4
MOST_PAGES = 6
PAGE_STILL = re.compile(r"page-(\d{5})")
SKIPPED = frozenset({"sure"})
HELD_SECONDS = 10.0
WORD = re.compile(r"[^\W_]{3,}")
_INCLUDE: ContextVar[bool | None] = ContextVar("pheasant_include_sponsors", default=None)
_HELD: dict[tuple[int, str], tuple[float, Any]] = {}
_LOCK = threading.Lock()


@contextmanager
def including_sponsors(wanted: bool | None) -> Iterator[None]:
    token = _INCLUDE.set(_INCLUDE.get() if wanted is None else bool(wanted))
    try:
        yield
    finally:
        _INCLUDE.reset(token)


def asked_for(operation: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(operation)
    def run(context: Any, request: Any, *args: Any, **named: Any) -> Any:
        wanted = getattr(getattr(request, "criteria", request), "include_sponsors", None)
        if wanted is None and asks_about_sponsors(str(getattr(request, "question", None) or "")):
            wanted = True
        with including_sponsors(wanted):
            return operation(context, request, *args, **named)

    return run


def left_out(config: Any, state: Any, artifact_ids: Sequence[str], question: str = "") -> set[str]:
    if state is None or not artifact_ids or wants_sponsors(question) or not any_places(state):
        return set()
    found = tables.places_in(state, artifact_ids)
    return {chunk_id for chunk_id, place in found.items() if skipped(config, state, place)}


def _held(state: Any, name: str, make: Any) -> Any:
    from pheasant.persistence import cache_key

    key = (cache_key.of(state.backend), name)
    with _LOCK:
        at, value = _HELD.get(key, (0.0, None))
        if at and time.monotonic() - at < HELD_SECONDS:
            return value
    value = make()
    with _LOCK:
        _HELD[key] = (time.monotonic(), value)
    return value


def forget() -> None:
    with _LOCK:
        _HELD.clear()


def any_places(state: Any) -> bool:
    return bool(_held(state, "any", lambda: bool(state.rows("SELECT 1 FROM chunk_places LIMIT 1"))))


def _skips(config: Any, state: Any, source_id: str) -> bool:
    if config is None:
        return True
    from pheasant.media import choices

    held = _held(
        state,
        f"sponsors:{source_id}",
        lambda: choices.for_source(config, state, source_id)[0].sponsors,
    )
    return held == "skip"


def wants_sponsors(query: str) -> bool:
    said = _INCLUDE.get()
    return asks_about_sponsors(query) if said is None else said


def skipped(config: Any, state: Any, place: dict[str, Any]) -> bool:
    mark = (place.get("sponsor") or {}).get("mark")
    return mark in SKIPPED and _skips(config, state, str(place.get("source_id") or ""))


def _chunk(hit: dict[str, Any]) -> str:
    node = str(hit.get("node_id") or "")
    return str(hit.get("chunk_id") or (node if node.startswith("chunk:") else ""))


def placed(
    config: Any, state: Any, query: str, *groups: list[dict[str, Any]]
) -> list[list[dict[str, Any]]]:
    if state is None or not any_places(state):
        return [list(group) for group in groups]
    ids = {chunk for group in groups for hit in group if (chunk := _chunk(hit))}
    found = tables.places(state, sorted(ids))
    if not found:
        return [list(group) for group in groups]
    include = wants_sponsors(query)
    out = []
    for group in groups:
        kept = []
        for hit in group:
            place = found.get(_chunk(hit))
            if place is not None:
                if not include and skipped(config, state, place):
                    continue
                if hit.get("still"):
                    page = place.get("page") and (_page_of(hit["still"]) or place["page"])
                    place = {**place, "still": hit["still"], "page": page, "matched": True}
                hit = {**hit, "place": place}
            kept.append(hit)
        out.append(kept)
    return out


def split(hits: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    return [h for h in hits if h.get("arm") != ARM], [h for h in hits if h.get("arm") == ARM]


def many(hit: dict[str, Any], path_prefix: str | None = None) -> int:
    place = hit.get("place") or {}
    if place.get("kind") not in {"moment", "recording", "page", "slide"}:
        return 1
    scoped = path_prefix and PurePosixPath(path_prefix).suffix
    if place.get("kind") in {"page", "slide"}:
        return MANY if scoped else 1
    return 40 if scoped else MANY


def preview(artifact_id: str, still: str | None) -> str | None:
    return f"/media/still?{urlencode({'document': artifact_id, 'name': still})}" if still else None


def play(artifact_id: str) -> str:
    return f"/media/play?{urlencode({'document': artifact_id})}"


def boxes(place: dict[str, Any], lines: Sequence[dict[str, Any]], words: str) -> list[dict]:
    wanted = {word.lower() for word in WORD.findall(words)}
    scored = []
    for order, region in enumerate(lines):
        found = {word.lower() for word in WORD.findall(str(region.get("text") or ""))}
        share = len(found & wanted)
        if share:
            scored.append((-share, order, region))
    return [{"text": r["text"], "box": r["box"]} for _, _, r in sorted(scored)[:MOST_BOXES]]


def _page_of(still: Any) -> int | None:
    found = PAGE_STILL.fullmatch(str(still or ""))
    return int(found[1]) if found else None


def _lines(state: Any, place: dict[str, Any], page: int) -> list[dict[str, Any]]:
    held = tables.part(state, place["content_id"], "page", page)
    return list((held or {}).get("lines") or [])


def _best_page(state: Any, place: dict[str, Any], query: str) -> dict[str, Any]:
    pages = [int(page) for page in place.get("pages") or []][:MOST_PAGES]
    if len(pages) < 2 or place.get("matched") or state is None or not _page_of(place.get("still")):
        return place
    wanted = {word.lower() for word in WORD.findall(query)}

    def share(page: int) -> int:
        text = " ".join(str(line.get("text") or "") for line in _lines(state, place, page))
        return len({word.lower() for word in WORD.findall(text)} & wanted)

    best = max(pages, key=share)
    return {**place, "page": best, "still": f"page-{best:05d}"}


def public(place: dict[str, Any], query: str = "", state: Any = None) -> dict[str, Any]:
    out = {
        name: place[name]
        for name in (
            "kind",
            "media",
            "n",
            "page",
            "pages",
            "start_ms",
            "end_ms",
            "still",
            "service",
            "content_id",
            "artifact_id",
            "label",
            "link",
        )
        if place.get(name) not in (None, "", [])
    }
    if "start_ms" in out:
        out["time"] = f"{clock(out['start_ms'])} to {clock(out['end_ms'])}"
        out["play"] = play(place["artifact_id"])
    if place.get("still"):
        out["preview"] = preview(place["artifact_id"], place["still"])
    for name in ("said", "shown", "seen"):
        if place.get(name):
            out[name] = place[name]
    if place.get("sponsor"):
        out["sponsor"] = place["sponsor"]
    if place.get("matched"):
        out["matched"] = True
    lines = place.get("regions") or []
    if not lines and place.get("page") and state is not None:
        lines = _lines(state, place, int(place["page"]))
    if lines:
        found = boxes(place, lines, query)
        if found:
            out["boxes"] = found
    return out


def finish(
    state: Any, query: str, results: list[dict[str, Any]], pictures: Sequence[dict[str, Any]] = ()
) -> None:
    matched = {_chunk(hit): hit["place"] for hit in pictures if hit.get("place")}
    for hit in results:
        if hit.get("place"):
            place = matched.get(_chunk(hit)) or _best_page(state, hit["place"], query)
            hit["place"] = public(place, query, state)
            hit.pop("still", None)


def with_pictures(engine: Any, modes: list[str]) -> list[str]:
    if getattr(engine, "pictures", None) is None or not {"hybrid", "vector"}.isdisjoint(modes):
        return modes
    return [*modes, "vector"]


def keep_matched(kept: dict[str, Any], other: dict[str, Any]) -> None:
    place = other.get("place") or {}
    if place.get("matched") and not (kept.get("place") or {}).get("matched"):
        kept["place"] = place


def is_recording(place: dict[str, Any] | None) -> bool:
    return bool(place) and place.get("kind") in {"moment", "recording"}  # type: ignore[union-attr]


def recording_path(path: str) -> bool:
    return kinds.suffix_of(path) in kinds.RECORDINGS
