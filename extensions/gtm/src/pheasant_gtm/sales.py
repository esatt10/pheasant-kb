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
# Customer segments a company names, as one vocabulary: industries and sizes.
# A phrase that names none of them is kept only when it ends at an
# organization or person noun ("business and residential package shippers"),
# so a verb that followed "helps" ("helps align people") is never a segment.
SEGMENTS: dict[str, tuple[str, ...]] = {
    "Manufacturing": (
        "manufacturing",
        "manufacturers",
        "manufacturer",
        "industrial companies",
        "discrete manufacturers",
        "process manufacturers",
    ),
    "Food & beverage": ("food and beverage", "food beverage", "food manufacturers", "beverage"),
    "Pharmaceuticals & life sciences": (
        "pharmaceutical",
        "pharmaceuticals",
        "pharma",
        "life sciences",
        "biotech",
        "biotechnology",
        "medical device",
        "medical devices",
    ),
    "Chemicals": ("chemical", "chemicals"),
    "Heavy equipment & machinery": ("heavy equipment", "machinery", "industrial equipment"),
    "Telecommunications": ("telecommunications", "telecom", "telecoms"),
    "Consumer products": (
        "consumer products",
        "consumer goods",
        "cpg",
        "product based businesses",
        "product driven companies",
        "product companies",
    ),
    "Retail & e-commerce": ("retail", "retailers", "e commerce", "ecommerce", "online sellers"),
    "Wholesale & distribution": (
        "distributors",
        "wholesale",
        "wholesalers",
        "wholesale distribution",
    ),
    "Logistics & transportation": (
        "logistics companies",
        "logistics providers",
        "3pls",
        "3pl",
        "carriers",
        "freight",
        "transportation companies",
    ),
    "Financial services": (
        "financial services",
        "financial institutions",
        "banks",
        "banking",
        "credit unions",
        "insurance",
        "insurers",
        "capital markets",
        "fintech",
        "asset managers",
    ),
    "Healthcare": ("healthcare", "health care", "hospitals", "health systems", "payers", "clinics"),
    "Public sector": (
        "public sector",
        "government",
        "governments",
        "government agencies",
        "municipalities",
        "state and local",
        "federal agencies",
    ),
    "Education": ("higher education", "universities", "colleges", "school districts", "k 12"),
    "Energy & utilities": ("energy", "utilities", "oil and gas", "power companies", "renewables"),
    "Technology & software": (
        "technology companies",
        "software companies",
        "saas companies",
        "high tech",
    ),
    "Professional services": (
        "professional services",
        "law firms",
        "accounting firms",
        "consulting firms",
    ),
    "Construction & real estate": (
        "construction",
        "contractors",
        "real estate",
        "property managers",
    ),
    "Automotive": ("automotive", "auto manufacturers", "dealerships"),
    "Aerospace & defense": ("aerospace", "defense", "defence"),
    "Media & entertainment": ("media companies", "publishers", "entertainment", "broadcasters"),
    "Hospitality": ("hospitality", "restaurants", "hotels"),
    "Agriculture": ("agriculture", "agribusiness", "farms", "growers"),
    "Mining & metals": ("mining", "metals", "steel"),
    "Nonprofits": ("nonprofits", "non profits", "nonprofit organizations", "charities"),
    "Small businesses": ("small businesses", "small business", "smbs", "smb", "startups"),
    "Mid-market companies": (
        "mid market",
        "midmarket",
        "mid sized",
        "midsized",
        "midsize",
        "middle market",
    ),
    "Enterprises": (
        "enterprises",
        "enterprise companies",
        "large enterprises",
        "fortune 500",
        "global 2000",
        "large organizations",
    ),
}
_SEGMENT_TERMS = sorted(
    ((term, label) for label, terms in SEGMENTS.items() for term in terms),
    key=lambda item: -len(item[0]),
)
_HEADS = frozenset(
    "companies businesses organizations organisations enterprises firms teams manufacturers "
    "retailers distributors wholesalers shippers carriers brands providers agencies institutions "
    "banks insurers hospitals clinics practices schools universities districts municipalities "
    "governments utilities operators developers merchants sellers startups nonprofits "
    "associations homeowners consumers patients students professionals leaders executives "
    "owners producers growers dealers contractors builders landlords".split()
)
_GENERIC = frozenset(
    "companies businesses organizations organisations firms teams customers clients people "
    "leaders executives owners professionals operators".split()
)
_LEADING = frozenset("the our your a an all many both every any some most".split())
_INDUSTRY_LIST = re.compile(
    r"\b(?:industries|sectors|markets|verticals)\b.{0,80}?\b(?:include|including|such as|like|"
    r"across|serve|serving|work with|specialize in)\b|\b(?:we (?:serve|work with|support|"
    r"partner with|specialize in)|our (?:clients|customers) (?:include|span|range))\b",
    re.I,
)
_SIZES = frozenset({"Small businesses", "Mid-market companies", "Enterprises"})
_SIZE_CONTEXT = re.compile(
    r"\b(?:serv\w*|for|help\w*|work\w* with|focus\w* on|built for|designed for|clients?|"
    r"customers?)\b",
    re.I,
)


def segments(text: str) -> set[str]:
    """Vocabulary segments named in ``text``."""

    found, normalized = set(), f" {words(text)} "
    for term, label in _SEGMENT_TERMS:
        if f" {term} " in normalized:
            found.add(label)
            normalized = normalized.replace(f" {term} ", " | ")
    return found


def segment_name(text: str) -> bool:
    """Whether ``text`` is nothing but segment names ("Food and Beverage",
    "Heavy Equipment"): an industry a page lists, never an offering."""

    normalized = f" {words(text)} "
    for term, _label in _SEGMENT_TERMS:
        normalized = normalized.replace(f" {term} ", " ")
    return bool(words(text)) and not set(normalized.split()) - {"and", "&"}


def audience(phrase: str) -> set[str]:
    """What a captured "built for ..." phrase says about who is served: its
    vocabulary segments, else the noun phrase itself when it ends at an
    organization or person noun, else nothing."""

    tokens = words(phrase).split()
    # The noun phrase ends at its first head noun, generic ones included:
    # "helps clients reinvent their businesses" names clients, not a segment
    # called "clients reinvent their businesses".
    head = next(
        (index for index, token in enumerate(tokens) if token in _HEADS or token in _GENERIC),
        None,
    )
    if head is None:
        return set()
    tokens = tokens[: head + 1]
    while tokens and tokens[0] in _LEADING:
        tokens.pop(0)
    named = segments(" ".join(tokens))
    if named:
        return named
    # "clients", "people", "customers": whoever they are, the phrase does not say.
    if tokens and tokens[-1] in _GENERIC and tokens[-1] not in _HEADS:
        return set()
    if not tokens or " ".join(tokens) in _GENERIC or not 2 <= len(tokens) <= 6:
        return set()
    return {" ".join(tokens)}


_INDUSTRY_PAGE = re.compile(
    r"(?:^|/)(?:industries|industry|sectors|markets|who-we-serve|verticals)(?:/|$)", re.I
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


_INDUSTRY_HEADING = re.compile(
    r"^(?:where we work|who we serve|(?:our |the )?(?:industries|sectors)(?: we serve)?)\s*[:?]?$",
    re.I,
)


def _listed_industries(lines: list[str]) -> set[str]:
    """The segments a page lists under an "Industries" heading, one per short
    title-case line, in the card layout large sites use (name, tagline,
    description). Ends at prose (two long lines in a row) or at another
    all-capitals heading."""

    found, long_run = set(), 0
    for line in lines:
        text = line.strip()
        count = len(text.split())
        if count > 12:
            long_run += 1
            if long_run >= 2:
                break
            continue
        long_run = 0
        named = segments(text) if count <= 6 and not text.endswith((".", "?", "!")) else set()
        if count >= 2 and text.isupper() and not named:
            break
        if named and offerings._title_case(text):
            found |= named
    return found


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
            industry_page = bool(_INDUSTRY_PAGE.search(path))
            every = text.splitlines()
            for index, line in enumerate(every):
                if len(line) < 28 or _DENIAL.search(line):
                    continue
                if subject(line, company) or re.match(r"^(?:built|designed) for", line, re.I):
                    for match in _AUDIENCE.finditer(line):
                        for segment in audience(match[1]):
                            buyers[segment].add(address)
                    if _SIZE_CONTEXT.search(line):
                        for segment in segments(line) & _SIZES:
                            buyers[segment].add(address)
                    if _INDUSTRY_LIST.search(line):
                        for segment in segments(line):
                            buyers[segment].add(address)
                        # "We specialize in ... industries" followed by the
                        # industries as headings.
                        for heading in every[index + 1 : index + 13]:
                            if len(heading.split()) > 5:
                                break
                            for segment in segments(heading):
                                buyers[segment].add(address)
            for index, line in enumerate(every):
                if _INDUSTRY_HEADING.match(line.strip()):
                    for segment in _listed_industries(every[index + 1 : index + 120]):
                        buyers[segment].add(address)
            if industry_page:
                # An industries page's headings are the segments it serves.
                for line in text.splitlines():
                    if 1 <= len(line.split()) <= 6 and not line.endswith((".", "?", "!")):
                        for segment in segments(line):
                            buyers[segment].add(address)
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
