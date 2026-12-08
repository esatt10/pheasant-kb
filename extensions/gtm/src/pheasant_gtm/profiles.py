"""Slot-directed descriptions, seller hypotheses, and coverage from admitted evidence."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator
from datetime import date

from pheasant_gtm import crawl
from pheasant_gtm.catalog import ResearchPlaybook, SellerProfile, SlotRule, words
from pheasant_gtm.evidence import _fresh, candidate, name_key, passages, subject
from pheasant_gtm.guard import suspicious
from pheasant_gtm.sources import Document, same_site

_DEFAULT_TERMS = {
    "activity": (
        "operates",
        "operate",
        "provides",
        "provide",
        "coordinates",
        "coordinate",
        "serves",
        "serve",
        "builds",
        "build",
        "develops",
        "develop",
        "manufactures",
        "sells",
        "delivers",
        "runs",
        "conducts",
        "offers",
    ),
    "markets": ("operates in", "serves customers in", "across", "markets", "regions"),
    "scale": ("employees", "associates", "customers", "megawatts", "aircraft", "fleet"),
    "ownership": ("subsidiary of", "owned by", "publicly traded", "nonprofit", "not for profit"),
    "business_model": ("subscription", "reportable segments", "revenue from", "membership fees"),
    "developments": ("announced", "launched", "opened", "expanded", "acquired", "completed"),
}
_SECTIONS = {
    "identity": ("name", "legal_name", "website"),
    "firmographics": ("industry", "employees", "annual_revenue", "city"),
    "offerings": ("business_activities", "products_services", "customer_segments"),
    "strategy": ("capabilities_in_development",),
    "financial_direction": ("annual_revenue", "revenue_fiscal_year"),
    "leadership": ("leadership",),
    "competitors": ("competitors",),
    "seller_fit": ("service_need_hypotheses",),
}
_SEARCHED = {
    "identity": {"official", "filing"},
    "firmographics": {"official", "filing"},
    "offerings": {"official", "filing"},
    "strategy": {"official", "filing", "jobs", "news"},
    "financial_direction": {"filing", "news"},
    "leadership": {"official", "filing"},
    "competitors": {"official", "filing", "external"},
    "seller_fit": {"official", "filing", "jobs", "news", "external"},
}
_GOVERNANCE = re.compile(
    r"\b(?:board of directors|board members?|committee charter|board meeting|meeting minutes|"
    r"proxy statement|corporate governance|our mission|our vision)\b",
    re.I,
)
_PROSE = re.compile(r"[\w ,.'’&()–—%$/:+-]{24,380}\Z")
_DECLINED = re.compile(
    r"\b(?:does not|do not|no longer|never|rumou?r|up to|scheduled to|planned to|expects? to)\b",
    re.I,
)
_FIRST_PERSON = {
    "operate": "operates",
    "provide": "provides",
    "coordinate": "coordinates",
    "serve": "serves",
    "build": "builds",
    "develop": "develops",
    "manufacture": "manufactures",
    "sell": "sells",
    "deliver": "delivers",
    "run": "runs",
    "conduct": "conducts",
    "offer": "offers",
    "maintain": "maintains",
    "help": "helps",
    "work": "works",
    "design": "designs",
    "implement": "implements",
    "support": "supports",
    "partner": "partners",
    "specialize": "specializes",
    "bring": "brings",
    "enable": "enables",
    "create": "creates",
    "combine": "combines",
    "focus": "focuses",
    "guide": "guides",
    "advise": "advises",
}
# Marketing asides that read as fragments once the sentence is about the
# company: "..., and we're just getting started."
_ASIDE = re.compile(
    r",?\s+and we(?:'|’)re\b[^.]*$|,?\s+(?:anything is possible|and more)\s*$", re.I
)
_TAGLINE = re.compile(
    r"\b(?:you|your|we(?:'|’)re|just getting started|anything is possible)\b", re.I
)
_ACTIVITY = re.compile(
    rf"^(?P<actor>we|[\w .,&'’()\-]{{1,100}}?)\s+"
    rf"(?:(?:is|are) (?:an?|the) [\w .,&'’()\-]{{1,90}}? that )?"
    rf"(?:{'|'.join(_DEFAULT_TERMS['activity'])})\b",
    re.I,
)


def _hits(normalized: str, terms: list[str] | tuple[str, ...]) -> int:
    return sum(f" {term} " in normalized for term in {words(item) for item in terms} if term)


def descriptions(
    docs: list[Document], website: str, company: str | None, playbook: ResearchPlaybook | None
) -> dict:
    rules = {
        name: SlotRule(
            slot=name,
            terms=list(terms),
            sources=["official", "filing", "news"]
            if name == "developments"
            else ["official", "filing"],
        )
        for name, terms in _DEFAULT_TERMS.items()
    }
    if playbook:
        # A playbook widens a slot: its terms join the defaults, and its
        # sources replace theirs, so an industry never finds less than none.
        for rule in playbook.slots:
            base = rules.get(rule.slot)
            terms = [*base.terms, *rule.terms] if base else list(rule.terms)
            rules[rule.slot] = SlotRule.model_construct(
                slot=rule.slot, terms=list(dict.fromkeys(terms)), sources=rule.sources
            )
    found = defaultdict(list)
    for doc in docs:
        if not doc.attributed or doc.quarantined or doc.kind not in {"official", "filing", "news"}:
            continue
        if not (same_site(doc.url, website) or doc.kind == "filing"):
            continue
        page_type = crawl.page_type(doc.url)
        if page_type in {"archive", "leadership", "legal", "customers", "careers", "posting"}:
            continue
        for line in doc.text.splitlines():
            for quote in re.split(r"(?<=[.!?])\s+(?=[A-Z])", line.strip()):
                if (
                    not _PROSE.fullmatch(quote)
                    or suspicious(quote)
                    or _DECLINED.search(quote)
                    or _GOVERNANCE.search(quote)
                    or not subject(quote, company)
                ):
                    continue
                normalized = f" {words(quote)} "
                for name, rule in rules.items():
                    if doc.kind not in rule.sources:
                        continue
                    if name == "activity" and (
                        page_type not in {"home", "about", "investors"}
                        and doc.kind != "filing"
                        or not (activity := _ACTIVITY.match(quote))
                        or not subject(activity["actor"], company)
                    ):
                        continue
                    matches = _hits(normalized, rule.terms)
                    if not matches:
                        continue
                    proof = candidate(name, quote, doc, quote, "pattern")["evidence"]
                    if "start" not in proof:
                        continue
                    priority = (
                        not _TAGLINE.search(quote),
                        doc.kind == "filing" and page_type != "home",
                        page_type == "about",
                        min(matches, 4),
                        -proof["start"],
                        doc.url,
                    )
                    found[name].append((priority, proof))
    result = {}
    for name, entries in found.items():
        unique = {}
        for _, proof in sorted(entries, key=lambda row: row[0], reverse=True):
            unique.setdefault(words(proof["quote"]), proof)
        result[name] = list(unique.values())[: 3 if name == "activity" else 1]
    return result


def lead(proof: dict, company: str | None) -> str:
    text = _ASIDE.sub("", proof["quote"].rstrip(". ")) or proof["quote"]
    if company and (match := re.match(r"^We (\w+) ", text, re.I)):
        verb = _FIRST_PERSON.get(match[1].casefold())
        if verb and re.fullmatch(r"[\w &.,'()\-]{1,120}", company):
            # "We align ..., then provide ... and implement ..." coordinates
            # each later verb with the first, so each takes the third person.
            tail = re.sub(
                r"\b(and|then) (" + "|".join(_FIRST_PERSON) + r")\b",
                lambda verb_match: f"{verb_match[1]} {_FIRST_PERSON[verb_match[2]]}",
                text[match.end() :],
            )
            text = f"{company} {verb} {tail}"
    return text.rstrip(".") + "."


def regulatory_activity(records: list[dict], names: list[str]) -> list[dict]:
    accepted = {name_key(name) for name in names}
    for record in records:
        citation = record["evidence"]
        quote = citation["quote"]
        match = _ACTIVITY.match(quote)
        if not match or _DECLINED.search(quote) or _GOVERNANCE.search(quote):
            continue
        actor = re.sub(r"\s+\([A-Z][A-Z0-9-]{1,15}\)$", "", match["actor"])
        if name_key(actor).removeprefix("the ") in accepted:
            return [citation]
    return []


def seller_matches(
    seller: SellerProfile | None,
    documents: list[Document],
    company: str | None,
    website: str,
    as_of: str,
) -> Iterator[dict]:
    if seller is None or suspicious(seller.model_dump_json()):
        return
    for doc in documents:
        if (
            not doc.attributed
            or doc.quarantined
            or doc.kind not in {"official", "filing", "news", "jobs"}
        ):
            continue
        # Build a closed set of literal proof. Independent news can only contribute
        # passages that explicitly name the target.
        if same_site(doc.url, website) or doc.kind in {"filing", "jobs"}:
            yield from _seller_rows(seller, doc, passages(doc), as_of)
        else:
            yield from _seller_rows(
                seller,
                doc,
                (
                    line
                    for line in passages(doc)
                    if subject(line, company, allow_first_person=False)
                ),
                as_of,
            )


def _seller_rows(seller: SellerProfile, doc: Document, excerpts, as_of: str):
    matches = set()
    for quote in excerpts:
        if suspicious(quote):
            continue
        text = f" {words(quote)} "
        for criterion in seller.criteria:
            key = (criterion.purpose, criterion.name)
            if key in matches or not _hits(text, criterion.terms):
                continue
            item = candidate(
                "service_need_hypotheses",
                criterion.name,
                doc,
                quote,
                "pattern",
                "Seller hypothesis",
            )
            if "start" not in item["evidence"]:
                continue
            if criterion.purpose == "need" and not _fresh(item["evidence"], 365, as_of):
                continue
            matches.add(key)
            yield {
                "criterion": criterion.name,
                "purpose": criterion.purpose,
                "question": criterion.question,
                "buyer_role": criterion.buyer_role,
                "evidence": item["evidence"],
            }


def coverage(profile: dict) -> dict:
    available = {
        row["kind"]
        for row in profile["source_outcomes"]
        if row["attributed"] and not row["quarantined"] and row.get("acquisition") != "regulatory"
    }
    observed = {"observed", "derived", "inferred", "estimated", "manual"}
    result = {}
    for section, keys in _SECTIONS.items():
        if section == "seller_fit":
            seller = profile.get("seller_profile")
            matches = seller.get("matches", []) if seller else []
            result[section] = {
                "status": "found"
                if matches
                else "searched_and_not_found"
                if seller
                else "not_searched",
                "source_types": sorted({row["evidence"]["source"] for row in matches}),
            }
            continue
        good = [key for key in keys if profile["fields"].get(key, {}).get("status") in observed]
        searched = sorted(available & _SEARCHED[section])
        status = (
            "found"
            if len(good) == len(keys)
            else "partly_found"
            if good
            else ("searched_and_not_found" if searched else "not_searched")
        )
        result[section] = {"status": status, "source_types": searched, "fields_found": good}
    for section, kinds, items in (
        ("technology", available, profile.get("technology_edges")),
        ("hiring", available & {"jobs"}, profile["signals"].get("jobs")),
        ("trigger_events", available & {"news", "filing"}, profile["signals"].get("news")),
        (
            "description",
            available & {"official", "filing"},
            profile.get("description_slots", {}).get("activity"),
        ),
    ):
        status = "found" if items else "searched_and_not_found" if kinds else "not_searched"
        if section == "hiring" and profile["crawl_coverage"]["job_urls_discovered"] and not kinds:
            status = "partly_found"
        result[section] = {"status": status, "source_types": sorted(kinds)}
    result["intent_and_visits"] = {
        "status": "not_available_from_public_sources",
        "source_types": [],
    }
    if plan := profile.get("regulatory"):
        searched = any(source["search_outcome"] == "searched" for source in plan["sources"])
        result["regulatory"] = {
            "status": "found"
            if plan["records"]
            else "searched_and_not_found"
            if searched
            else "not_searched",
            "source_types": ["regulator"] if searched else [],
        }
    return result


def technology_edges(items: list[dict], as_of: str) -> list[dict]:
    grouped = defaultdict(dict)
    legacy = {
        "internal_use": "uses",
        "hiring": "hiring_for",
        "change_in_progress": "evaluating_or_migrating",
        "product_or_integration": "mentioned",
        "public_website": "public_website",
        "hiring_platform": "uses_for_hiring",
        "featured_logo": "featured_platform",
        "mentioned": "mentioned",
    }
    reference_date = date.fromisoformat(as_of)
    for item in items:
        if item["field"] not in {"technology_stack", "web_technologies"} or item["method"] in {
            "model",
            "ide",
        }:
            continue
        proof = item["evidence"]
        relation = proof.get("relation") or legacy.get(proof.get("context"), "mentioned")
        grouped[(item["value"], relation)].setdefault(proof["url"], proof)
    result = []
    for (name, relation), sources in sorted(grouped.items()):
        evidence = sorted(
            sources.values(),
            key=lambda row: (row["published"] or row["accessed_at"], row["url"]),
            reverse=True,
        )
        dated = sorted({(row["published"] or row["accessed_at"])[:10] for row in evidence})
        observed = sorted({row["accessed_at"][:10] for row in evidence})
        channels = sorted({row.get("channel", row["source"]) for row in evidence})
        age = max(0, (reference_date - date.fromisoformat(dated[-1])).days)
        half_life = {
            "public_website": 90,
            "hiring_for": 180,
            "uses_for_hiring": 180,
            "dns_verification": 1095,
        }.get(relation, 365)
        result.append(
            {
                "name": name,
                "catalog_id": evidence[0].get("catalog_id") or words(name).replace(" ", "-"),
                "category": evidence[0].get("category"),
                "kind": evidence[0].get("kind") or "product",
                "tier": evidence[0].get("tier") or "core",
                "relation": relation,
                "evidence": evidence[:8],
                "source_classes": channels,
                "first_seen": observed[0],
                "last_seen": observed[-1],
                "intensity": len(dated),
                "as_of": as_of,
                "recency_weight": round(2 ** (-age / half_life), 4),
                "confidence_basis": "cross-channel" if len(channels) > 1 else "single-channel",
            }
        )
    return result
