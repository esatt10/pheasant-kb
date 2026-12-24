from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

from pheasant.drafts import ADDED_LABEL, SCHEMA, forms
from pheasant.drafts.document import state_of, units
from pheasant.drafts.theme import theme

PASSAGE_CHARS = 2000
WITHHELD = "You don't have access to this passage."


def export_view(
    document: dict[str, Any], *, readable: Callable[[dict[str, Any]], bool] | None = None
) -> dict[str, Any]:
    order: dict[int, int] = {}
    sections = []
    for section in document.get("sections") or []:
        blocks = []
        for block in section.get("blocks") or []:
            held = []
            for unit in block["sentences"]:
                for number in unit["citations"]:
                    order.setdefault(int(number), len(order) + 1)
                held.append(
                    {
                        "id": unit["id"],
                        "text": unit["text"],
                        **({"cells": list(unit["cells"])} if "cells" in unit else {}),
                        "origin": unit["origin"],
                        "state": state_of(unit),
                        "citations": [order[int(n)] for n in unit["citations"]],
                    }
                )
            blocks.append(
                {**{k: v for k, v in block.items() if k != "sentences"}, "sentences": held}
            )
        sections.append(
            {
                "id": section["id"],
                "role": section["role"],
                "title": section["title"],
                "heading": section["heading"],
                "job": section["job"],
                "blocks": blocks,
            }
        )
    by_index = {int(s["index"]): s for s in document.get("sources") or []}
    citations = [
        _citation(by_index[old], new, readable) for old, new in order.items() if old in by_index
    ]
    brief = document.get("brief") or {}
    form = forms.by_intent(str(brief.get("intent") or ""))
    return {
        "schema": SCHEMA,
        "id": document["id"],
        "revision": int(document["revision"]),
        "title": document["title"],
        "knowledge_base": document["knowledge_base"],
        "created_at": document["created_at"],
        "updated_at": document["updated_at"],
        "brief": {
            "intent": brief.get("intent"),
            "form": form["name"] if form else None,
            "outcome": form["outcome"] if form else None,
            "reader": _value(brief, "reader"),
            "scope": _value(brief, "scope"),
            "latitude": _value(brief, "latitude"),
            "answers": [
                {"id": key, "value": entry.get("value"), "by": entry.get("by")}
                for key, entry in brief.items()
                if isinstance(entry, dict) and entry.get("value")
            ],
        },
        "sections": sections,
        "not_covered": [
            {"section": s["title"], "text": s["gap"]}
            for s in document.get("sections") or []
            if s.get("gap")
        ],
        "citations": citations,
        "support": copy.deepcopy(document.get("support") or _support(sections)),
        "theme": theme()["version"],
    }


def _value(brief: dict[str, Any], key: str) -> str | None:
    entry = brief.get(key)
    return str(entry.get("value")) if isinstance(entry, dict) and entry.get("value") else None


def _support(sections: list[dict[str, Any]]) -> dict[str, Any]:
    from pheasant.drafts.document import refresh

    return refresh({"brief": {}, "sections": copy.deepcopy(sections)})["support"]


def _citation(
    source: dict[str, Any], number: int, readable: Callable[[dict[str, Any]], bool] | None
) -> dict[str, Any]:
    allowed = source.get("availability") != "withheld" and (readable is None or readable(source))
    entry = {
        "index": number,
        "source": source.get("source"),
        "path": source.get("path"),
        "section": source.get("section"),
        "availability": "captured" if allowed else "withheld",
        "passage": str(source.get("text") or "")[:PASSAGE_CHARS] if allowed else WITHHELD,
    }
    if source.get("status") in {"changed", "gone"}:
        entry["changed"] = source["status"]
    if source.get("url"):
        entry["url"] = source["url"]
    if source.get("origin") == "served":
        entry["origin"] = "served"
        entry["note"] = str((source.get("validity") or {}).get("note") or "")
    return entry


def where(citation: dict[str, Any]) -> str:
    parts = [
        citation.get("source"),
        citation.get("path"),
        citation.get("section"),
        citation.get("note"),
    ]
    return " · ".join(str(part) for part in parts if part)


def summary(view: dict[str, Any]) -> str:
    support = view["support"]
    total = int(support.get("total") or 0)
    if not total:
        return "Nothing is written yet."
    parts = [f"{support['backed']} of {total} sentences are backed by a source."]
    weak = int(support["partly"]) + int(support["not_backed"]) + int(support["stale"])
    if weak:
        parts.append(f"{weak} cite{'s' if weak == 1 else ''} a source that doesn't fully back it.")
    if support["unchecked"]:
        parts.append(f"{support['unchecked']} not checked yet.")
    own = int(support["no_citation"])
    if own:
        parts.append(
            f"{own} {'is' if own == 1 else 'are'} the writer's own view and "
            f"carr{'ies' if own == 1 else 'y'} no number."
        )
    added = int(support["added"])
    if added:
        parts.append(
            f"{added} {'was' if added == 1 else 'were'} added by pheasant and "
            f"marked “{ADDED_LABEL}”."
        )
    return " ".join(parts)


def meta(view: dict[str, Any]) -> str:
    day = str(view["updated_at"])[:10]
    name = view["brief"].get("form") or "Draft"
    return f"{name} · {view['knowledge_base']} · {day} · revision {view['revision']}"


def lead(view: dict[str, Any]) -> list[tuple[str, str]]:
    brief = view["brief"]
    found = []
    if brief.get("reader"):
        found.append(("For", str(brief["reader"])))
    if brief.get("outcome"):
        found.append(("Helps you", str(brief["outcome"])))
    return found


def stamp(view: dict[str, Any]) -> str:
    return f"Draft {view['id']}, revision {view['revision']}"


def section_numbers(section: dict[str, Any]) -> list[int]:
    return sorted({number for unit in units(section) for number in unit["citations"]})
