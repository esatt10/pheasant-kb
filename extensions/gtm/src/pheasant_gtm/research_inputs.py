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


# Keys of a pack that describe when it applies rather than what it researches.
_SELECTION = ("technologies", "naics", "keywords")


def selected_pack(
    request: Request, industry: str = "", code: str = "", public: bool = False
) -> str | None:
    """The playbook a run uses: the one asked for, else the NAICS code's most
    specific match, else the first whose words the industry names, else the
    public-company playbook for a listed company."""
    if request.industry_pack:
        return request.industry_pack
    shipped = packs()
    matches = [
        (len(prefix), pack)
        for pack, data in shipped.items()
        for prefix in data.get("naics", [])
        if code and code.startswith(prefix)
    ]
    if matches:
        return max(matches, key=lambda row: row[0])[1]
    text = f" {words(industry)} "
    for pack, data in shipped.items():
        if any(f" {words(term)} " in text for term in data.get("keywords", [])):
            return pack
    return "public_company" if public else None


def listing() -> dict:
    """Every shipped playbook: what it is for and when it is chosen."""
    from pheasant_gtm.naics import titles

    names = titles()
    return {
        "playbooks": [
            {
                "id": pack,
                "name": data["name"],
                "version": data.get("version", "1"),
                "naics": [
                    {"code": prefix, "title": names.get(prefix)} for prefix in data.get("naics", [])
                ],
                "keywords": data.get("keywords", []),
                "slots": [rule["slot"] for rule in data.get("slots", [])],
                "technologies": len(data.get("technologies", [])),
            }
            for pack, data in packs().items()
        ],
        "selection": "industry_pack when set; else the longest NAICS prefix match; else the "
        "first playbook whose keywords the industry names; else public_company for a "
        "listed company. A playbook's terms add to the default evidence terms.",
    }


def effective(
    request: Request, pack: str | None
) -> tuple[ResearchPlaybook | None, list[TechnologyWatch]]:
    data = packs().get(pack, {})
    watch = [TechnologyWatch.model_validate(row) for row in data.get("technologies", [])]
    active = request.playbook
    if not active and data:
        active = ResearchPlaybook.model_validate(
            {k: v for k, v in data.items() if k not in _SELECTION}
        )
    # Watch-list entries deliberately take precedence over the shipped pack.
    names = {words(entry.name): entry for entry in [*watch, *request.watch_list]}
    return active, [entry for entry in names.values() if not suspicious(entry.model_dump_json())]


def digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
