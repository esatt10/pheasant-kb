from __future__ import annotations

import json
import re
from functools import cache
from importlib.resources import files
from typing import Any

SHAPES = ("paragraph", "list", "steps", "table")
READY_KINDS = ("min_items", "has_text", "mentions", "cited", "shaped", "max_words")


@cache
def _data() -> dict[str, Any]:
    return json.loads(files("pheasant.drafts").joinpath("forms.json").read_text(encoding="utf-8"))


def forms() -> tuple[dict[str, Any], ...]:
    return tuple(_data()["forms"])


def intents() -> tuple[str, ...]:
    return tuple(form["intent"] for form in forms())


def by_intent(intent: str) -> dict[str, Any] | None:
    wanted = str(intent or "").strip().lower().replace("-", "_").replace(" ", "_")
    for form in forms():
        names = {form["intent"], form["id"].replace("-", "_"), form["label"].lower()}
        names.add(form["label"].lower().replace(" ", "_"))
        if wanted in names or wanted == form["name"].lower().replace(" ", "_"):
            return form
    return None


def kin(role: str) -> tuple[str, ...]:
    return next((tuple(group) for group in _data()["kin"] if role in group), ())


def levels() -> tuple[dict[str, Any], ...]:
    return tuple(_data()["latitude"]["levels"])


def level(name: str) -> dict[str, Any] | None:
    wanted = str(name or "").strip().lower()
    return next((entry for entry in levels() if entry["id"] == wanted), None)


def default_level() -> str:
    return str(_data()["latitude"]["default"])


def latitude_question() -> str:
    return str(_data()["latitude"]["question"])


def stricter(first: str, second: str) -> bool:
    order = [entry["id"] for entry in levels()]
    return order.index(first) < order.index(second)


def public_catalog() -> dict[str, Any]:
    return {
        "intents": [
            {
                "id": form["intent"],
                "label": form["label"],
                "form": form["id"],
                "name": form["name"],
                "outcome": form["outcome"],
                "sections": [
                    {key: section[key] for key in ("role", "title", "job", "shape")}
                    for section in form["sections"]
                ],
                "ready_when": [rule["text"] for rule in form["ready"]],
            }
            for form in forms()
        ],
        "latitude": [
            {key: entry[key] for key in ("id", "label", "cap", "summary")} for entry in levels()
        ],
        "default_latitude": default_level(),
    }


@cache
def _cues(form_id: str) -> tuple[re.Pattern[str], ...]:
    form = next(entry for entry in forms() if entry["id"] == form_id)
    return tuple(re.compile(rf"(?<!\w)(?:{cue})(?!\w)", re.I) for cue in form["cues"])


def score_intents(text: str) -> list[tuple[str, int]]:
    found = []
    for form in forms():
        hits = [m for pattern in _cues(form["id"]) if (m := pattern.search(text or ""))]
        weight = sum(1 + len(hit.group(0).split()) for hit in hits)
        if hits and min(hit.start() for hit in hits) < 24:
            weight += 1
        found.append((form["intent"], weight))
    return sorted(found, key=lambda pair: -pair[1])
