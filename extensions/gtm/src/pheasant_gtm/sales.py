"""Dated events and analyst questions grounded in admitted publisher evidence."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from urllib.parse import urlsplit

from pheasant_gtm import offerings
from pheasant_gtm.catalog import words
from pheasant_gtm.evidence import subject
from pheasant_gtm.field_report import evidence_id, first_party_pages
from pheasant_gtm.sources import Document, date_value, host
from pheasant_gtm.technology import technologies

_EXCLUDED = re.compile(
    r"(?:^|/)(?:blog|news|careers|jobs|customer.stories|case.studies|"
    r"customer.reviews|marketplace|partners|community)(?:/|$)",
    re.I,
)
_AUDIENCE = re.compile(
    r"\b(?:built to help|built for|designed for|serves?|helps?|offerings for|services for)\s+"
    r"([a-z][a-z0-9 -]{2,90}?)(?=[.!?,;]|\s+(?:to|with|by|across|who)\b|$)",
    re.I,
)
_DENIAL = re.compile(
    r"\b(?:not designed for|not intended for|not for|no longer|do(?:es)? not serve)\b", re.I
)
_DATES = re.compile(r"/(20\d{2})[/-](\d{2})[/-](\d{2})(?:/|-)")
_EVENT_RULES = (
    (
        "technology_transition",
        "Technology transition announced",
        r"\b(?:transitioning to|migrating to|implemented|rolled out)\b",
    ),
    (
        "acquisition",
        "Acquisition announced",
        r"\b(?:completed (?:its|the) acquisition|acquired|signed an agreement to acquire)\b",
    ),
    (
        "expansion",
        "Expansion announced",
        r"\b(?:expanded|opened|will open)\b.{0,70}"
        r"\b(?:location|market|facility|distribution center|base)\b",
    ),
    (
        "partnership",
        "Partnership announced",
        r"\b(?:announced a partnership|entered a partnership|partnered with)\b",
    ),
    (
        "product_launch",
        "Product launch announced",
        r"\b(?:launched|introduced|announced)\b.{0,80}\b(?:product|service|platform)\b",
    ),
)


def archived(
    profile: dict, pages: dict, *, recover_offers: bool = True
) -> tuple[dict, list[dict], list[dict]]:
    """Read the verified issuer's audiences, products, and dated developments."""
    buyers = defaultdict(set)
    signals = {}
    documents = []
    as_of = date_value(profile.get("as_of"))
    company = profile.get("company") or host(profile["website"]).split(".")[0].title()
    for source, page in first_party_pages(profile, pages, ("official", "filing", "news")):
        address = source["url"]
        path = urlsplit(address).path
        title, _, text = page["text"].partition("\n")
        lines = [line for line in text.splitlines() if len(line) >= 28 and not _DENIAL.search(line)]
        if source["kind"] in {"official", "external"} and not _EXCLUDED.search(path):
            documents.append(Document(address, title, "official", text, attributed=True))
            for line in lines:
                if subject(line, company) or re.match(r"^(?:built|designed) for", line, re.I):
                    for match in _AUDIENCE.finditer(line):
                        phrase = words(match[1])
                        if 1 <= len(phrase.split()) <= 8:
                            buyers[phrase].add(address)
        stamp = date_value(source["published"])
        if not stamp and (matched := _DATES.search(path)):
            stamp = date_value("-".join(matched.groups()))
        if (
            not stamp
            or not as_of
            or not 0 <= (date.fromisoformat(as_of) - date.fromisoformat(stamp)).days <= 365
        ):
            continue
        for line in lines:
            if not subject(line, company):
                continue
            for event_type, default, pattern in _EVENT_RULES:
                if not re.search(pattern, line, re.I):
                    continue
                label = default
                if event_type == "technology_transition":
                    tech = technologies(line, kind=source["kind"], path=path, first_party=True)
                    if name := next(iter(tech), None):
                        label = f"{name} transition announced"
                key = (label, stamp)
                event_date = re.search(
                    r"\b(?:on|effective|completed on)\s+(20\d{2}-\d{2}-\d{2})\b", line
                )
                signal = signals.setdefault(
                    key,
                    {
                        "text": label,
                        "date": stamp,
                        "event_date": date_value(event_date[1]) if event_date else None,
                        "published_date": source["published"],
                        "observed_date": date_value(source.get("accessed_at")),
                        "event_type": event_type,
                        "kind": "company publication",
                        "sources": set(),
                        "quote": line[:380],
                        "question": "Has the announced change completed, and what work remains?",
                    },
                )
                signal["sources"].add(address)
    anchor = profile.get("configured_domain")
    website = f"https://{anchor}/" if anchor else profile["website"]
    found, _ = offerings.inventory(documents, website, company) if recover_offers else ([], {})
    return dict(buyers), list(found), list(signals.values())


def briefing(
    fields: dict, offers: list[dict], signals: list[dict], seller: dict | None = None
) -> dict:
    recent = []
    questions = []
    for signal in sorted(signals, key=lambda row: (row["date"], row["text"]), reverse=True)[:3]:
        refs = sorted(evidence_id(url) for url in signal["sources"])
        recent.append(
            {
                **{
                    key: signal[key]
                    for key in (
                        "text",
                        "date",
                        "kind",
                        "event_type",
                        "event_date",
                        "published_date",
                    )
                },
                "evidence_ids": refs,
            }
        )
        if not seller:
            questions.append({"text": signal["question"], "evidence_ids": refs})
    if seller:
        added = set()
        for row in seller.get("matches", []):
            if row["question"] not in added:
                added.add(row["question"])
                questions.append(
                    {
                        "text": row["question"],
                        "evidence_ids": [evidence_id(row["evidence"]["url"])],
                        "status": "hypothesis",
                        "purpose": row["purpose"],
                        "buyer_role": row["buyer_role"],
                    }
                )
    elif not questions and offers:
        questions.append(
            {
                "text": "Which documented offering is most relevant to this account?",
                "evidence_ids": offers[0]["evidence_ids"][:4],
            }
        )
    fit = None
    if seller:
        matches = seller.get("matches", [])
        positives = {
            evidence_id(row["evidence"]["url"]) for row in matches if row["purpose"] == "fit"
        }
        negatives = {
            evidence_id(row["evidence"]["url"])
            for row in matches
            if row["purpose"] == "disqualifier"
        }
        fit = {
            "status": "disqualification_signal"
            if negatives
            else "fit_signal"
            if positives
            else "insufficient_evidence",
            "evidence_ids": sorted(positives | negatives),
        }
    return {"signals": recent, "questions": questions[:4], **({"fit": fit} if fit else {})}
