"""U.S. public records discoverable by the target's NAICS industry."""

import json
from functools import cache
from importlib.resources import files
from urllib.parse import urlsplit

from pheasant_gtm.catalog import words
from pheasant_gtm.evidence import candidate, name_key, passages, title_segments
from pheasant_gtm.guard import suspicious
from pheasant_gtm.naics import classification, titles
from pheasant_gtm.sources import Document, host, same_site


@cache
def sources() -> dict[str, dict]:
    catalog = files("pheasant_gtm").joinpath("regulatory_sources.json")
    return json.loads(catalog.read_text(encoding="utf-8"))


def routes(code: str) -> list[dict]:
    if code not in titles():
        return []
    sector = classification(code, "reference")["sector_code"]
    matched = []
    for key, record in sources().items():
        matches = [
            prefix
            for prefix in record["naics"]
            if prefix == sector or ("-" not in code and code.startswith(prefix))
        ]
        if matches:
            specificity = max(2 if "-" in prefix else len(prefix) for prefix in matches)
            matched.append((specificity, key, record))
    return [
        {"id": key, **record}
        for _, key, record in sorted(matched, key=lambda row: (-row[0], row[1]))
    ]


def matches_url(route: dict, address: str) -> bool:
    parts = urlsplit(address)
    authority = host(address)
    path = parts.path.casefold().rstrip("/")
    prefixes = route.get("paths", {}).get(authority)
    return (
        parts.scheme == "https"
        and authority in route["hosts"]
        and bool(path)
        and not path.endswith((".pdf", ".zip", ".xls", ".xlsx", ".csv"))
        and (
            prefixes is None
            or any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes)
        )
    )


def evidence(route: dict, doc: Document, names: list[str], website: str, as_of: str) -> dict | None:
    if doc.quarantined or not matches_url(route, doc.url):
        return None
    if doc.published and doc.published > as_of:
        return None
    labels = {name_key(name) for name in names if not suspicious(name)} - {""}
    title = f" {words(doc.title)} "
    headings = {words(part) for part in title_segments(doc.title)} | {words(doc.title)}
    linked = any(same_site(link, website) for link, _ in doc.links)
    # The agency's title can identify a multi-word organization. Short names
    # and references buried in a record need a link to the verified website.
    named = {name for name in labels if f" {name} " in title and len(name.split()) >= 2}
    candidates = labels if linked else named
    for quote in passages(doc):
        if not 24 <= len(quote) <= 380 or suspicious(quote):
            continue
        normalized = f" {words(quote)} "
        if normalized.strip() in headings or not any(
            f" {name} " in normalized for name in candidates
        ):
            continue
        proof = candidate("regulatory_record", doc.title, doc, quote, "pattern")["evidence"]
        if "start" in proof:
            return {
                "route": route["id"],
                "publisher": route["publisher"],
                "subject_scope": route["scope"],
                "match_basis": "official_site_link" if linked else "organization_named_in_title",
                "evidence": {**proof, "source": "regulator"},
            }
    return None
