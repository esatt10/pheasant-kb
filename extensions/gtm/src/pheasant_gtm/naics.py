"""Offline lookup for the U.S. Census Bureau's 2022 NAICS structure."""

import re
from collections import Counter
from functools import cache
from importlib.resources import files
from os.path import commonprefix

EDITION = 2022
_RANGES = {
    "32": "31-33",
    "33": "31-33",
    "31": "31-33",
    "44": "44-45",
    "45": "44-45",
    "48": "48-49",
    "49": "48-49",
}


@cache
def titles() -> dict[str, str]:
    lines = (
        files("pheasant_gtm").joinpath("naics_2022.tsv").read_text(encoding="utf-8").splitlines()
    )
    return dict(line.split("\t", 1) for line in lines if line and not line.startswith("#"))


def classification(code: str, source: str) -> dict:
    labels = titles()
    sector = _RANGES.get(code[:2], code[:2])
    return {
        "edition": EDITION,
        "code": code,
        "sector_code": sector,
        "industry": labels[sector],
        "sub_industry": labels[code] if code != sector else None,
        "source": source,
    }


def catalog() -> dict:
    return {"edition": EDITION, "codes": [classification(code, "reference") for code in titles()]}


def _terms(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{3,}", text.casefold())) - {
        "and",
        "the",
        "for",
        "other",
        "all",
        "general",
        "miscellaneous",
        "company",
        "services",
    }


@cache
def _indexed_titles() -> tuple[dict[str, set[str]], Counter]:
    groups = {
        code: _terms(label) for code, label in titles().items() if len(code) <= 4 or "-" in code
    }
    return groups, Counter(term for tokens in groups.values() for term in tokens)


def shortlist(evidence: str, limit: int = 6) -> list[tuple[str, str]]:
    """Retrieve valid broad codes from activity wording before any decision call."""
    query = _terms(evidence)
    groups, frequencies = _indexed_titles()
    matches = []
    for code, tokens in groups.items():
        shared = query & tokens
        if len(shared) >= 2:
            relevance = sum(1 / frequencies[term] for term in sorted(shared)) / len(tokens) ** 0.5
            matches.append((relevance, code))
    return [(code, titles()[code]) for _, code in sorted(matches, reverse=True)[:limit]]


def search_scope(evidence: str) -> str | None:
    """Use the common valid ancestor of activity matches for discovery."""
    codes = [code for code, _ in shortlist(evidence)]
    if not codes:
        return None
    if len(codes) == 1:
        return codes[0]
    sectors = {_RANGES.get(code[:2], code[:2]) for code in codes}
    if len(sectors) != 1:
        return None
    prefix = commonprefix(codes)
    return next(
        (prefix[:size] for size in range(len(prefix), 2, -1) if prefix[:size] in titles()),
        next(iter(sectors)),
    )
