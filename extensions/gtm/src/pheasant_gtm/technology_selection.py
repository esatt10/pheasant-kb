"""Choosing which catalogued technologies a run looks for, and listing the catalog.

The catalog is large on purpose: a curated core tier with per-name case and
context rules, and an extended tier built from the O*NET software catalog. A
request narrows it with a ``TechnologySelection`` (families, then single names),
which resolves here to a ``Scope``: the selected names and the aliases the
matcher may try. A technology outside the scope is neither matched nor allowed
to hide a shorter selected spelling, and coverage reports its category as
``not_selected`` rather than as a search that found nothing.

Both the HTTP and the MCP listing call ``listing``; a run calls ``resolve``.
"""

from __future__ import annotations

import json
from functools import lru_cache

from pheasant_gtm.catalog import TechnologySelection
from pheasant_gtm.tech_taxonomy import CONCEPTS, canonical_category, members
from pheasant_gtm.technology import (
    ALL,
    EXTENDED_CATALOG,
    PRACTICE_FAMILIES,
    SPELLINGS,
    TECHNOLOGY_CATEGORY,
    TECHNOLOGY_KIND,
    TECHNOLOGY_TIER,
    TIERS,
    WEB_TECHNOLOGY,
    Scope,
    canonical_name,
    scope_for,
)

MAX_LISTING = 500
_DEFAULT = {
    "tiers": sorted(TIERS),
    "kinds": ["practice", "product"],
    "families": [],
    "exclude_families": [],
    "include": [],
    "exclude": [],
}


def _tier(name: str) -> str:
    # Website markup fingerprints are curated with the core tier.
    return TECHNOLOGY_TIER.get(name, "core")


def _kind(name: str) -> str:
    return TECHNOLOGY_KIND.get(name, "product")


def _known(value: str) -> str:
    name = canonical_name(value)
    if name not in TECHNOLOGY_CATEGORY and name not in WEB_TECHNOLOGY:
        raise ValueError(
            f"Unknown technology: {value!r}. List catalogued names with list_gtm_technologies."
        )
    return name


def _concept(value: str) -> str:
    concept = canonical_category(value)
    if concept is None:
        raise ValueError(
            f"Unknown technology family: {value!r}. "
            "List family IDs with get_gtm_technology_taxonomy."
        )
    return concept


def _normalized(selection: TechnologySelection) -> dict:
    return {
        "tiers": sorted(set(selection.tiers)),
        "kinds": sorted(set(selection.kinds)),
        "families": sorted({_concept(value) for value in selection.families}),
        "exclude_families": sorted({_concept(value) for value in selection.exclude_families}),
        "include": sorted({_known(value) for value in selection.include}),
        "exclude": sorted({_known(value) for value in selection.exclude}),
    }


@lru_cache(maxsize=64)
def _scope(key: str) -> Scope:
    spec = json.loads(key)
    if spec == _DEFAULT:
        return ALL
    names = {
        name
        for name in (*TECHNOLOGY_CATEGORY, *WEB_TECHNOLOGY)
        if _tier(name) in spec["tiers"] and _kind(name) in spec["kinds"]
    }
    if spec["families"]:
        chosen = set().union(*(members(concept) for concept in spec["families"]))
        names &= chosen
    for concept in spec["exclude_families"]:
        names -= members(concept)
    names |= set(spec["include"])
    names -= set(spec["exclude"])
    if not names:
        raise ValueError("The technology selection leaves nothing to look for")
    return scope_for(frozenset(names))


def resolve(selection: TechnologySelection | None) -> Scope:
    """The scope a request's selection names; refuses unknown names and families."""
    if selection is None:
        return ALL
    return _scope(json.dumps(_normalized(selection), sort_keys=True))


def summary(selection: TechnologySelection | None) -> dict:
    """What a run recorded about its selection: the digest and what it named."""
    if selection is None:
        return {
            "digest": ALL.digest,
            "technologies": len(TECHNOLOGY_CATEGORY) + len(WEB_TECHNOLOGY),
        }
    spec = _normalized(selection)
    scope = resolve(selection)
    total = len(TECHNOLOGY_CATEGORY) + len(WEB_TECHNOLOGY)
    return {
        "digest": scope.digest,
        "technologies": total if scope.names is None else len(scope.names),
        **{key: value for key, value in spec.items() if value != _DEFAULT[key]},
    }


def _row(name: str) -> dict:
    return {
        "name": name,
        "aliases": list(SPELLINGS.get(name, ())),
        "family": TECHNOLOGY_CATEGORY.get(name, "Public website"),
        "tier": _tier(name),
        "kind": _kind(name),
    }


def listing(
    *,
    family: str | None = None,
    tier: str | None = None,
    kind: str | None = None,
    query: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict:
    """The catalog's families with counts, or one family's technologies a page at a time.

    ``query`` filters names and spellings by substring, across every family
    when no family is given.
    """
    if tier is not None and tier not in TIERS:
        raise ValueError(f"tier must be one of {', '.join(TIERS)}")
    if kind is not None and kind not in {"product", "practice"}:
        raise ValueError("kind must be product or practice")
    if not 1 <= limit <= MAX_LISTING:
        raise ValueError(f"limit must be between 1 and {MAX_LISTING}")
    if offset < 0:
        raise ValueError("offset must not be negative")
    sources = {"extended": EXTENDED_CATALOG["source"]}
    if family is None and not query:
        families = []
        for concept in CONCEPTS:
            names = members(concept.id)
            counts = {key: sum(1 for name in names if _tier(name) == key) for key in TIERS}
            families.append(
                {
                    "id": concept.id,
                    "label": concept.label,
                    "kind": concept.kind,
                    "broader": list(concept.broader),
                    "counts": counts,
                    "examples": sorted(name for name in names if _tier(name) == "core")[:8],
                }
            )
        return {
            "families": families,
            "totals": {
                key: sum(
                    1 for name in (*TECHNOLOGY_CATEGORY, *WEB_TECHNOLOGY) if _tier(name) == key
                )
                for key in TIERS
            },
            "practice_families": sorted(PRACTICE_FAMILIES),
            "sources": sources,
        }
    names = members(_concept(family)) if family else {*TECHNOLOGY_CATEGORY, *WEB_TECHNOLOGY}
    needle = query.casefold().strip() if query else ""
    rows = [
        _row(name)
        for name in sorted(names, key=lambda value: (_tier(value) != "core", value.casefold()))
        if (tier is None or _tier(name) == tier)
        and (kind is None or _kind(name) == kind)
        and (
            not needle
            or any(needle in spelling.casefold() for spelling in (name, *SPELLINGS.get(name, ())))
        )
    ]
    return {
        "family": _concept(family) if family else None,
        "total": len(rows),
        "offset": offset,
        "technologies": rows[offset : offset + limit],
        "sources": sources,
    }
