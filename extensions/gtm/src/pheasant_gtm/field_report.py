"""Cited, deterministic explanations built from screened company evidence."""

from __future__ import annotations

import re
from hashlib import sha256

from pheasant_gtm import profiles
from pheasant_gtm.guard import suspicious
from pheasant_gtm.sources import Document, plausible_prose, same_site
from pheasant_gtm.technology import TECHNOLOGY_CATEGORY

VERSION = 16

_COMPANY_NAME = re.compile(r"[\w][\w &.,'()\-]{0,100}")

_TECH_EVIDENCE = {
    "internal_use": "Sources describe company use.",
    "change_in_progress": "Sources describe implementation, migration, or expansion.",
    "hiring": "A hiring source mentions this technology.",
    "product_or_integration": "A product or integration source mentions this technology.",
    "public_website": "Detected in the public website markup.",
    "hiring_platform": "The company's job postings are served from this platform.",
    "featured_logo": "The company website shows this technology's logo.",
    "mentioned": "A source mentions this technology.",
}
_SIGNAL_EVIDENCE = {
    "capabilities_in_development": (
        "Hiring or published activity suggests this capability is developing."
    ),
    "service_need_hypotheses": "Research signals suggest a possible service need.",
}
_FIELD_EVIDENCE = {
    "identity": "Verified against the matched company website.",
    "metadata": "Reported in publisher metadata.",
    "structured": "Reported in publisher structured data.",
    "pattern": "Supported by a literal published statement.",
}


def first_party_pages(profile: dict, pages: dict, kinds=("official", "filing")):
    """Read admitted issuer pages, including a verified site's parent domain."""
    website = profile["website"]
    configured = profile.get("configured_domain")
    parent = f"https://{configured}/" if configured else website
    issuer = parent if same_site(website, parent) else website
    archived = {page["url"]: page for page in pages.values()}
    for row in profile["source_outcomes"]:
        address = row["url"]
        if (
            not row["attributed"]
            or row["quarantined"]
            or not same_site(address, issuer)
            or (
                row["kind"] not in kinds
                and not (row["kind"] == "external" and "official" in kinds and issuer != website)
            )
        ):
            continue
        page = archived.get(address)
        if page and plausible_prose(page["text"][:16384]) and not suspicious(page["text"]):
            yield row, page


def company_overview(profile: dict, pages: dict, name: str | None) -> dict:
    """Present the selected activity slots for the company under review."""
    company = name or profile.get("company")
    selected = profile.get("description_slots", {}).get("activity", [])
    if not selected:
        archived = [
            Document(
                row["url"],
                "",
                "official" if row["kind"] == "external" else row["kind"],
                page["text"].partition("\n")[2],
                attributed=True,
                published=row["published"],
            )
            for row, page in first_party_pages(profile, pages)
        ]
        primary = profile.get("configured_domain")
        website = f"https://{primary}/" if primary else profile["website"]
        selected = profiles.descriptions(archived, website, company, None).get("activity", [])
    if not selected:
        return {}
    return {
        "summary": profiles.lead(selected[0], company),
        "mission": None,
        "clauses": [(row["quote"], {row["url"]}) for row in selected],
        "products": {},
    }


def _join(items: list[str]) -> str:
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + ", and " + items[-1]


def offering_overview(company: str | None, inventory: list[dict]) -> dict:
    products = {item["name"]: set(item["sources"]) for item in inventory}
    clause = "offers " + _join(sorted(products))
    name = company if company and _COMPANY_NAME.fullmatch(company) else "The company"
    return {
        "summary": f"{name} {clause}.",
        "mission": None,
        "clauses": [(clause, set().union(*products.values()))],
        "products": products,
    }


def evidence_id(url: str) -> str:
    return sha256(url.encode()).hexdigest()[:24]


def item_details(key: str, entry: dict, values: list, source_urls) -> list[dict]:
    """Keep the type and strength of evidence attached to each published value."""
    details = []
    for item in entry.get("items") or [entry]:
        value = item["value"]
        if value not in values:
            continue
        grouped: dict[str, set[str]] = {}
        for citation in item["evidence"]:
            url = citation["url"]
            if url not in source_urls:
                continue
            description = (
                _TECH_EVIDENCE.get(citation.get("context"), _TECH_EVIDENCE["mentioned"])
                if key in {"technology_stack", "web_technologies"}
                else _SIGNAL_EVIDENCE.get(key, _FIELD_EVIDENCE.get(item.get("method", "")))
            )
            if fiscal := re.fullmatch(r"FY 20\d\d, [A-Z]{3}", citation.get("context") or ""):
                description = f"Reported amount for {fiscal[0]}."
            if not description:
                continue
            grouped.setdefault(description, set()).add(evidence_id(url))
        for description, ids in sorted(grouped.items()):
            details.append(
                {
                    "value": value,
                    "text": description,
                    "evidence_ids": sorted(ids),
                    **(
                        {
                            "category": citation.get("category")
                            or TECHNOLOGY_CATEGORY.get(value, "Technology")
                        }
                        if key == "technology_stack"
                        else {}
                    ),
                }
            )
    return details
