from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from pheasant.persistence import pack_tables
from pheasant.search import pack_index

NOTES = {
    "catching_up": "meaning search is still being prepared for this part",
    "text_only": "this part is searched by keyword and graph only",
}


ENDED = "its subscription ended, so only your own notes in it were searched"
MODELS = "searched by keyword and graph only: a question asks at most three meaning-search models"


def block(
    state: Any, knowledge_bases: Iterable[str], unavailable: Iterable[str] = ()
) -> dict[str, Any] | None:
    named = list(dict.fromkeys(str(kb) for kb in knowledge_bases if kb))
    gone = sorted(set(unavailable))
    partial = pack_tables.partial(state)
    behind = [kb for kb in named if kb in partial]
    followed = pack_tables.followed(state)
    ended = [kb for kb in named if (followed.get(kb) or {}).get("detail", {}).get("closed")]
    skipped = pack_index.unasked(state, named)
    if not behind and not gone and not ended and not skipped:
        return None
    parts = [
        {
            "knowledge_base": kb,
            "status": partial[kb]["status"].replace("_", " "),
            "passages_waiting": partial[kb]["waiting"],
            "note": NOTES.get(partial[kb]["status"], NOTES["catching_up"]),
        }
        for kb in behind
    ]
    parts += [
        {"knowledge_base": kb, "status": "unreachable", "note": "this part was not searched"}
        for kb in gone
    ]
    parts += [{"knowledge_base": kb, "status": "ended", "note": ENDED} for kb in ended]
    parts += [{"knowledge_base": kb, "status": "text only", "note": MODELS} for kb in skipped]
    away = {*gone, *ended, *skipped}
    rest = [kb for kb in named if kb not in partial and kb not in away]
    meaning = "partial" if rest or not behind else "none"
    if behind and any(partial[kb]["status"] == "catching_up" for kb in behind):
        meaning = "partial"
    other = "partial" if gone or ended else "full"
    return {"meaning": meaning, "keyword": other, "graph": other, "parts": parts}


def for_union(context: Any, union: Any) -> dict[str, Any] | None:
    gone = [kb for cut in union.cuts for kb in cut.unavailable]
    return block(context.state, union.retrieval_names, gone)


def attach(payload: dict[str, Any], found: dict[str, Any] | None) -> dict[str, Any]:
    if found is not None:
        payload["coverage"] = found
    return payload
