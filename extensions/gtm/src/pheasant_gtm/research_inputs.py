"""Versioned run inputs and compiled industry defaults."""

from __future__ import annotations

import hashlib
import json
from functools import cache
from importlib.resources import files

from pheasant_gtm.catalog import Request, ResearchPlaybook, TechnologyWatch, words
from pheasant_gtm.guard import suspicious


@cache
def packs() -> dict:
    return json.loads(files("pheasant_gtm").joinpath("research_packs.json").read_text())


def selected_pack(
    request: Request, industry: str = "", code: str = "", public: bool = False
) -> str | None:
    if request.industry_pack:
        return request.industry_pack
    text = words(industry)
    if code.startswith("22") or any(
        term in text
        for term in (
            "electric power",
            "electric services",
            "transmission organization",
            "utilities",
        )
    ):
        return "utilities"
    if code.startswith("481") or any(
        term in text for term in ("airline", "air transport", "air carrier")
    ):
        return "aviation"
    return "public_company" if public else None


def effective(
    request: Request, pack: str | None
) -> tuple[ResearchPlaybook | None, list[TechnologyWatch]]:
    data = packs().get(pack, {})
    watch = [TechnologyWatch.model_validate(row) for row in data.get("technologies", [])]
    active = request.playbook
    if not active and data:
        active = ResearchPlaybook.model_validate(
            {k: v for k, v in data.items() if k != "technologies"}
        )
    # Watch-list entries deliberately take precedence over the shipped pack.
    names = {words(entry.name): entry for entry in [*watch, *request.watch_list]}
    return active, [entry for entry in names.values() if not suspicious(entry.model_dump_json())]


def digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
