"""Publish searchable context from code-owned data and corroborated facts."""

from __future__ import annotations

import re
from typing import Any

from pheasant_gtm import field_report, sales, web_archive
from pheasant_gtm.catalog import DEFAULT_FIELDS, FieldSpec, Scalar, words
from pheasant_gtm.evidence import _ACTIVITIES, _THEMES, business_activity_statement, normalize
from pheasant_gtm.guard import suspicious
from pheasant_gtm.naics import classification as naics_classification
from pheasant_gtm.naics import titles as naics_titles
from pheasant_gtm.sources import date_value, host, root
from pheasant_gtm.tech_taxonomy import canonical_category, technology_labels
from pheasant_gtm.technology import TECHNOLOGY_CATEGORY, WEB_TECHNOLOGY

_VOCABULARIES = {
    "technology_stack": TECHNOLOGY_CATEGORY,
    "web_technologies": WEB_TECHNOLOGY,
    "business_activities": _ACTIVITIES,
    "capabilities_in_development": frozenset(_THEMES),
}
_FIRMOGRAPHICS = {"employees", "founded_year", "is_public", "annual_revenue", "revenue_fiscal_year"}
_HUBSPOT = {
    "name": "Name",
    "domain": "Company domain name",
    "website": "Website URL",
    "industry": "Industry",
    "industry_group": "Industry group",
    "employees": "Number of employees",
    "employee_range": "Employee range",
    "annual_revenue": "Annual revenue",
    "is_public": "Is public",
    "founded_year": "Year founded",
    "country_code": "Country/Region code",
    "web_technologies": "Web Technologies",
}
_MAPPED = {"industry", "industry_group", "employee_range", "annual_revenue", "web_technologies"}
_DEFAULT_BY_KEY = {spec.key: spec for spec in DEFAULT_FIELDS}


def _lower(name: str) -> str:
    """Title-case words in running text, acronyms kept: "System Selection"
    reads "system selection", "ERP Advisory" reads "ERP advisory"."""

    return " ".join(
        word.lower() if word[:1].isupper() and word[1:].islower() else word for word in name.split()
    )


def _series(items: list[str]) -> str:
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + ", and " + items[-1]


def profile_statement(company: str, fields: dict, featured: list[str]) -> str | None:
    """One functional paragraph from resolved fields: what the company offers,
    who it says it serves, and the platforms its own website features. Every
    clause restates a published field, so it carries those fields' evidence."""

    from pheasant_gtm.sales import SEGMENTS

    def values(key: str) -> list[str]:
        entry = fields.get(key) or {}
        if entry.get("status") not in {"observed", "derived", "manual"}:
            return []
        value = entry.get("value")
        return [value] if isinstance(value, str) else list(value or [])

    sizes = {"Small businesses", "Mid-market companies", "Enterprises"}
    offers = sorted(values("products_services"), key=lambda name: (len(name.split()) > 4, name))
    segments = values("customer_segments")
    industries = [name for name in segments if name not in sizes]
    scale = [name for name in segments if name in sizes]
    clauses = []
    if offers:
        clauses.append(f"{company} offers {_series([_lower(name) for name in offers[:5]])}.")
    if industries:
        named = [name.lower() if name in SEGMENTS else name for name in industries[:7]]
        sentence = f"It names {_series(named)} among the customers it serves"
        if scale:
            sentence += f", with a focus on {_series([name.lower() for name in scale])}"
        clauses.append(sentence + ".")
    elif scale:
        clauses.append(f"It focuses on {_series([name.lower() for name in scale])}.")
    if featured:
        clauses.append(f"Its website features {_series(featured[:6])}.")
    if not clauses:
        return None
    if not offers:
        clauses[0] = clauses[0].replace("It ", f"{company} ", 1)
    return " ".join(clauses)


_CONFIDENCE_LEVEL = {"industry": "sector", "industry_group": "industry", "naics_code": "industry"}


def _classification_confidence(classification: dict, key: str) -> dict:
    """How far an inferred industry can be trusted, and why: the score at the
    field's own level, its band, the phrases behind it and what else fit."""

    value = (classification.get("confidence") or {}).get(_CONFIDENCE_LEVEL[key])
    if value is None:
        return {}
    basis = classification.get("basis") or []
    phrases = sorted({phrase for row in basis[:2] for phrase in row.get("phrases", ())})[:6]
    return {
        "confidence": value,
        "confidence_label": "high" if value >= 0.8 else "medium" if value >= 0.55 else "low",
        "inference": {
            "method": classification.get("method"),
            "phrases": phrases,
            "alternatives": classification.get("alternatives", [])[:3],
            **(
                {"sic": basis[0]["sic"], "sic_title": basis[0].get("sic_title")}
                if basis and basis[0].get("sic")
                else {}
            ),
        },
    }


# Short identity and contact facts a company states about itself on its own
# site or in a filing. Each must have the shape of what it names, so a
# sentence of publisher prose never reaches context through one of them.
_PLACE = r"[^\W\d_][\w .,'&()/-]{0,79}"
_PUBLIC_TEXT = {
    "legal_name": re.compile(r"[\w&][\w .,'&()/-]{1,159}"),
    "parent_company": re.compile(r"[\w&][\w .,'&()/-]{1,159}"),
    "address": re.compile(r"[\w#][\w .,'#&()/-]{4,199}"),
    "city": re.compile(_PLACE),
    "region": re.compile(_PLACE),
    "country": re.compile(_PLACE),
    "postal_code": re.compile(r"[A-Za-z0-9][A-Za-z0-9 -]{1,11}"),
    "phone": re.compile(r"\+?[\d ().-]{7,24}"),
    "ticker": re.compile(r"[A-Z][A-Z0-9.-]{0,9}"),
    "revenue_currency": re.compile(r"[A-Z]{3}"),
    "linkedin_company": re.compile(
        r"https://(?:[a-z]{2,3}\.)?linkedin\.com/company/[A-Za-z0-9_.%-]{1,100}/?"
    ),
    "linkedin_handle": re.compile(r"company/[A-Za-z0-9_.%-]{1,100}"),
    "facebook_company": re.compile(r"https://(?:www\.|m\.)?facebook\.com/[A-Za-z0-9._-]{1,100}/?"),
    "twitter_handle": re.compile(r"[A-Za-z0-9_]{1,15}"),
}


def _public_text(spec: FieldSpec, entry: dict, values: list) -> list[Scalar]:
    shape = _PUBLIC_TEXT[spec.key]
    if not any(cite["source"] in {"official", "filing"} for cite in entry["evidence"]):
        return []
    return [
        value
        for value in values
        if isinstance(value, str)
        and shape.fullmatch(value)
        and (spec.key != "phone" or sum(ch.isdigit() for ch in value) >= 7)
        and not suspicious(value)
    ]


def _fact_values(spec: FieldSpec, entry: dict, extras: set | None = None) -> list[Scalar]:
    raw = entry["value"]
    values = raw if isinstance(raw, list) else [raw]
    if spec.key in _PUBLIC_TEXT and spec == _DEFAULT_BY_KEY.get(spec.key):
        return _public_text(spec, entry, values)
    if spec.key in _VOCABULARIES or extras is not None:
        allowed = set(_VOCABULARIES.get(spec.key, ())) | (extras or set())
        return sorted({value for value in values if isinstance(value, str) and value in allowed})
    if spec.key == "naics_code":
        return [value for value in values if isinstance(value, str) and value in naics_titles()]
    if spec.key == "country_code":
        return [
            value
            for value in values
            if isinstance(value, str)
            and len(value) == 2
            and value.isascii()
            and value.isupper()
            and value.isalpha()
        ]
    if spec.type == "enum":
        # Only the operator's configured options can become text in context.
        return [value for value in values if value in spec.options]
    official = spec.key in _FIRMOGRAPHICS and any(
        cite["source"] in {"official", "filing"} for cite in entry["evidence"]
    )
    if entry.get("independent_origins", 0) < 2 and not official:
        return []
    return [value for value in values if type(value) in {bool, int, float}]


_reference = field_report.evidence_id
# Identity has its own path (the configured company, the matched site); derived
# fields, and the industry a NAICS code names, follow what they derive from.
NOT_OVERRIDABLE = frozenset({"name", "domain", "website", "industry", "industry_group"})

#: How an operator's value meets a later research pass. ``until_confident``
#: stands until research finds a different value with high confidence;
#: ``always`` stands until it is cleared. A value stored before the choice
#: existed was set under the promise of ``always``.
KEEP = ("until_confident", "always")
HIGH_CONFIDENCE = 0.8
# Short facts a later pass can contradict. Prose and lists are the operator's
# wording: research rewords them every pass, which is not a contradiction.
_FACT_TEXT = frozenset({"naics_code", "country_code", "tax_status", "ntee_code", "timezone"})


def settable(spec: FieldSpec) -> bool:
    return spec.key not in NOT_OVERRIDABLE and not spec.derive_from


def supersedable(spec: FieldSpec) -> bool:
    return not spec.multiple and (
        spec.type != "text" or spec.key in _PUBLIC_TEXT or spec.key in _FACT_TEXT
    )


def confident(entry: dict) -> bool:
    """Whether research's value for a field is one a manual value yields to:
    observed or derived with citations, or inferred at high confidence."""

    if entry.get("value") in (None, []) or entry.get("withheld"):
        return False
    if entry.get("status") in {"observed", "derived"}:
        return bool(entry.get("evidence_ids"))
    confidence = entry.get("confidence")
    return (
        entry.get("status") == "inferred"
        and isinstance(confidence, int | float)
        and (confidence >= HIGH_CONFIDENCE)
    )


def research_value(entry: dict) -> Any:
    """The value research publishes for a field, under any manual value."""

    if entry.get("status") == "manual":
        return (entry.get("research") or {}).get("value")
    return None if entry.get("withheld") else entry.get("value")


def override_value(spec: FieldSpec, value: Any) -> Any:
    """An operator's value in its field's own type, or ValueError saying why not."""

    if not settable(spec):
        raise ValueError(f"{spec.key} cannot be set manually")
    if spec.key == "naics_code" and str(value).strip() not in naics_titles():
        raise ValueError("naics_code takes a 2022 NAICS code, such as 541512")
    if spec.multiple != isinstance(value, list):
        raise ValueError(f"{spec.key} takes {'a list' if spec.multiple else 'a single value'}")
    items = value if spec.multiple else [value]
    if not 1 <= len(items) <= 50:
        raise ValueError(f"{spec.key} takes 1 to 50 values")
    output = []
    for item in items:
        normalized = normalize(spec, item)
        if isinstance(normalized, str) and suspicious(normalized):
            raise ValueError(f"{spec.key} contains text that reads as an instruction")
        if normalized not in output:
            output.append(normalized)
    return output if spec.multiple else output[0]


def apply_overrides(specs: list[FieldSpec], fields: dict, overrides: dict) -> None:
    """Lay an operator's values over the researched ones. What research found
    stays beside each one as ``research``, so a disagreement stays visible.

    A value kept ``until_confident`` yields when research now holds a value
    it is confident of that differs from what research held when the value
    was set: the field publishes research's value, and ``manual`` keeps the
    operator's with ``outcome`` ``superseded`` (or ``confirmed`` when the two
    agree), so it can be restored. Research saying what it said before, or
    saying it without confidence, never displaces it."""

    by_key = {spec.key: spec for spec in specs}
    applied = set()
    for key, override in sorted(overrides.items()):
        if key not in by_key or key not in fields:
            continue
        try:
            value = override_value(by_key[key], override["value"])
        except (ValueError, KeyError, TypeError):
            continue
        entry = fields[key]
        keep = override.get("keep") if override.get("keep") in KEEP else "always"
        manual = {
            **{
                name: override[name]
                for name in ("note", "set_at", "restored_at")
                if override.get(name)
            },
            "keep": keep,
        }
        found = entry.get("value")
        if (
            keep == "until_confident"
            and supersedable(by_key[key])
            and confident(entry)
            and found != override.get("research")
        ):
            entry["manual"] = {
                **manual,
                "value": value,
                "outcome": "confirmed" if found == value else "superseded",
            }
            continue
        entry["research"] = {
            name: entry[name]
            for name in ("status", "value", "estimate", "evidence_ids", "confidence")
            if entry.get(name) not in (None, [])
        }
        for name in ("reason", "estimate", "confidence", "confidence_label", "inference"):
            entry.pop(name, None)
        entry.update(
            status="manual",
            value=value,
            withheld=False,
            evidence_ids=[],
            manual=manual,
        )
        applied.add(key)
    if "naics_code" in applied:
        named = naics_classification(fields["naics_code"]["value"], "manual")
        for key, label in (
            ("industry", named["industry"]),
            ("industry_group", named["sub_industry"]),
        ):
            if key not in fields:
                continue
            entry = fields[key]
            for name in ("reason", "estimate", "confidence", "confidence_label", "inference"):
                entry.pop(name, None)
            entry.update(
                status="derived" if label else "missing",
                value=label,
                withheld=False,
                evidence_ids=[],
            )
    for spec in specs:
        upstream = fields.get(spec.derive_from or "")
        if spec.key not in fields or not upstream or spec.derive_from not in applied:
            continue
        band = next((row for row in spec.bands if upstream["value"] <= row.through), None)
        entry = fields[spec.key]
        for name in ("reason", "estimate"):
            entry.pop(name, None)
        entry.update(
            status="derived" if band else "missing",
            value=band.value if band else None,
            withheld=False,
            evidence_ids=[],
        )


def field_results(fields: dict, related: dict | None = None) -> dict:
    """Stable, analyst-only values and citations for the indexed revision."""

    def attributed(entry: dict) -> dict:
        return {
            **{
                key: entry[key]
                for key in (
                    "value",
                    "status",
                    "reason",
                    "method",
                    "independent_origins",
                    "derived_from",
                )
                if key in entry
            },
            "evidence": [
                {
                    **{
                        key: cite.get(key)
                        for key in ("url", "title", "source", "published", "quote", "context")
                    },
                    **{
                        key: cite[key]
                        for key in (
                            "registry",
                            "basis",
                            "path",
                            "period_end",
                            "currency",
                            "relation",
                            "category",
                            "catalog_id",
                            "kind",
                            "tier",
                            "start",
                            "end",
                        )
                        if cite.get(key) is not None
                    },
                }
                for cite in entry.get("evidence", [])
            ],
        }

    related = related or {}
    return {
        key: {
            **attributed(entry),
            **{
                group: [attributed(choice) for choice in entry[group]]
                for group in ("items", "alternatives", "proposals")
                if entry.get(group)
            },
            **(
                {
                    "related": [
                        {
                            "id": row["id"],
                            "url": row["url"],
                            "title": row["title"],
                            "source": row["source"],
                            "published": row["published"],
                            "quote": row["text"],
                        }
                        for row in related[key]
                    ]
                }
                if key in related
                else {}
            ),
        }
        for key, entry in fields.items()
    }


def curated(
    specs: list[FieldSpec],
    profile: dict,
    company: str | None,
    pages: dict | None = None,
    inventory: list[dict] | None = None,
    overrides: dict | None = None,
) -> dict:
    """The published, typed projection. Publisher prose stays in private evidence.

    ``overrides`` are an operator's values (``manual``), kept until cleared."""
    sources = {
        row["url"]: row
        for row in profile["source_outcomes"]
        if row["attributed"] and not row["quarantined"]
    }
    overview = field_report.company_overview(profile, pages or {}, company)
    buyers, recovered, sales_signals = sales.archived(profile, pages or {})
    linked = {
        row["name"]: row
        for row in profile.get("technology_edges", [])
        if row["relation"] != "public_website"
    }
    seller = profile.get("seller_profile")
    offers_by_id = {item["id"]: dict(item) for item in inventory or ()}
    for item in recovered:
        existing = offers_by_id.setdefault(item["id"], dict(item))
        existing["sources"] = sorted(set(existing["sources"]).union(item["sources"]))
    inventory = list(offers_by_id.values())
    if not overview and recovered:
        overview = field_report.offering_overview(company or profile.get("company"), recovered)
    evidence: dict[str, dict] = {}
    fields = {}

    def reference(address: str, *, field: str | None = None) -> None:
        source = sources.get(address)
        if source is None:
            return
        evidence_id = _reference(address)
        entry = evidence.setdefault(
            evidence_id,
            {
                "id": evidence_id,
                "kind": source["kind"],
                "publisher": host(address),
                "published": source["published"],
                "field_keys": [],
            },
        )
        if field is not None:
            entry["field_keys"].append(field)

    domain = host(profile["website"])
    classification = profile.get("classification")
    fallback = bool((profile["identity"].get("selected") or {}).get("fallback_url"))
    publisher_only = fallback and profile.get("configured_domain") not in {None, domain}
    reference(profile["website"])
    for entries in profile["signals"].values():
        for entry in entries:
            reference(entry["url"])
    for signal in sales_signals:
        for address in signal["sources"]:
            reference(address)
    for match in (seller or {}).get("matches", []):
        reference(match["evidence"]["url"])
    offer_rows = []
    for item in inventory or ():
        if not (urls := set(item["sources"]) & sources.keys()):
            continue
        offer_rows.append(
            {
                **{key: item[key] for key in ("id", "name", "kind", "role")},
                "evidence_ids": sorted(_reference(address) for address in urls),
                **{
                    key: [
                        {
                            "value": value,
                            "evidence_ids": sorted(_reference(url) for url in addresses),
                        }
                        for value, addresses in terms.items()
                    ]
                    for key, terms in item["facets"].items()
                },
            }
        )
    offer_fields = {"products_services": {}, "customer_segments": buyers, "support_services": {}}
    for item in inventory or ():
        key = "support_services" if item["kind"] == "support" else "products_services"
        offer_fields[key].setdefault(item["name"], set()).update(item["sources"])
        for field, facet in (("customer_segments", "buyers"), ("support_services", "support")):
            for value, urls in item["facets"].get(facet, {}).items():
                offer_fields[field].setdefault(value, set()).update(urls)
    for spec in specs:
        entry = profile["fields"][spec.key]
        ready = entry["status"] in {"observed", "derived", "inferred", "estimated"}
        extras = (
            set(linked)
            if spec.key == "technology_stack"
            else {match["criterion"] for match in (seller or {}).get("matches", [])}
            if spec.key == "service_need_hypotheses"
            else None
        )
        values = _fact_values(spec, entry, extras) if ready else []
        status = entry["status"]
        if spec.key == "business_activities" and values:
            supported = {
                item["value"]
                for item in entry.get("items", ())
                if any(
                    business_activity_statement(cite["quote"], profile.get("company") or company)
                    for cite in item["evidence"]
                )
            }
            values = [value for value in values if value in supported]
            if not values:
                status = "missing"
        if spec.key == "name" and company:
            values, status = [company], "derived" if not ready else status
        if ready and spec.key in {"domain", "website"}:
            values = (
                {
                    "domain": [domain],
                    "website": [root(profile["website"])],
                }[spec.key]
                if not publisher_only
                else []
            )
        confidence = None
        citations = {row["url"] for row in entry["evidence"]}
        if classification and spec.key in {"naics_code", "industry", "industry_group"}:
            label = classification[
                {"naics_code": "code", "industry": "industry", "industry_group": "sub_industry"}[
                    spec.key
                ]
            ]
            if label:
                values, status = [label], "derived"
                if classification["source"] in {"inferred", "proposed", "registry"}:
                    # A registry's SIC code mapped to NAICS is derived; the
                    # mapping still carries a confidence and its filing.
                    if classification["source"] != "registry":
                        status = "inferred"
                    confidence = _classification_confidence(classification, spec.key)
                    citations.update(
                        address
                        for row in classification.get("basis", ())
                        for address in row.get("evidence_urls", ())
                    )
        detail = None
        if (
            overview
            and spec == _DEFAULT_BY_KEY.get(spec.key)
            and status in {"missing", "observed", "derived"}
        ):
            clauses = overview["clauses"]
            if spec.key == "products_services":
                clauses = [
                    (product, urls) for product, urls in sorted(overview["products"].items())
                ]
            elif spec.key == "description" and overview["mission"]:
                clauses = [
                    (text, urls)
                    for text, urls in clauses
                    if overview["mission"].endswith(f"{text}.")
                ]
            if (
                spec.key in {"about", "description", "business_activities", "products_services"}
                and clauses
            ):
                summary = overview["summary"]
                if spec.key == "products_services":
                    summary = (
                        "Named products include " + ", ".join(text for text, _ in clauses) + "."
                    )
                elif spec.key == "description":
                    summary = overview["mission"] or summary
                detail = {
                    "summary": summary,
                    "statements": [
                        {"text": text, "evidence_ids": sorted(_reference(url) for url in urls)}
                        for text, urls in clauses
                    ],
                }
                citations.update(url for _, urls in clauses for url in urls)
                if spec.key in {"about", "description"}:
                    values, status = [summary], "observed"
                elif spec.key == "products_services":
                    values, status = [text for text, _ in clauses], "observed"
        if (
            (observed := offer_fields.get(spec.key))
            and spec == _DEFAULT_BY_KEY.get(spec.key)
            and status in {"missing", "observed", "derived"}
        ):
            values = sorted(set(values) | observed.keys(), key=str.casefold)
            status = "observed"
            citations.update(url for urls in observed.values() for url in urls)
            detail = {
                **(detail or {}),
                "items": [
                    {
                        "value": value,
                        "text": "The company identifies this audience in its published material."
                        if spec.key == "customer_segments"
                        else "Documented in first-party offering evidence.",
                        "evidence_ids": sorted(_reference(url) for url in urls),
                    }
                    for value, urls in sorted(observed.items())
                ],
            }
        if (
            classification
            and classification["source"] == "reported"
            and spec.key in {"industry", "industry_group"}
        ):
            citations.update(row["url"] for row in profile["fields"]["naics_code"]["evidence"])
        for item in entry.get("items", []):
            if item["value"] in values:
                citations.update(row["url"] for row in item["evidence"])
        for address in sorted(citations):
            reference(address, field=spec.key)
        detail_items = field_report.item_details(spec.key, entry, values, sources.keys())
        if detail_items:
            detail = {**(detail or {}), "items": [*(detail or {}).get("items", ()), *detail_items]}
        fields[spec.key] = {
            "definition": spec.model_dump(mode="json"),
            "status": status,
            "value": (values if spec.multiple else values[0]) if values else None,
            "withheld": entry["value"] is not None and not values,
            "evidence_ids": sorted(
                _reference(address) for address in citations if address in sources
            ),
            **({"detail": detail} if detail else {}),
            **(confidence or {}),
            **({"estimate": entry["estimate"]} if values and status == "estimated" else {}),
            **({"reason": entry["reason"]} if not values and entry.get("reason") else {}),
            **(
                {"related_passage_count": len(profile["related_passages"].get(spec.key, []))}
                if "related_passages" in profile
                else {}
            ),
        }
    apply_overrides(specs, fields, overrides or {})
    featured = sorted(
        {
            item["value"]
            for item in profile["fields"].get("technology_stack", {}).get("items", [])
            if item["value"] in (fields.get("technology_stack", {}).get("value") or [])
            and any(cite.get("relation") == "featured_platform" for cite in item["evidence"])
        }
    )
    description = fields.get("description")
    if (
        description
        and description["status"] != "manual"
        and description["definition"] == _DEFAULT_BY_KEY["description"].model_dump(mode="json")
    ):
        statement = profile_statement(company or domain, fields, featured)
        if statement:
            narrative = description["value"] if isinstance(description["value"], str) else ""
            description["detail"] = {**description.get("detail", {}), "profile": statement}
            description["value"] = f"{statement} {narrative}".strip()
            if description["status"] == "missing":
                description["status"] = "derived"
            description["withheld"] = False
            description.pop("reason", None)
            description["evidence_ids"] = sorted(
                {
                    *description["evidence_ids"],
                    *(
                        ref
                        for key in ("products_services", "customer_segments", "technology_stack")
                        for ref in fields.get(key, {}).get("evidence_ids", [])
                    ),
                }
            )
    technology = []
    for key in ("technology_stack", "web_technologies"):
        for item in profile["fields"].get(key, {}).get("items", []):
            name = item["value"]
            if name not in (fields[key]["value"] or []):
                continue
            relations: dict[tuple[str, str], set[str]] = {}
            for cite in item["evidence"]:
                relation = cite.get("relation") or cite.get("context")
                if relation and cite["url"] in sources:
                    relationship = cite.get("context") or relation
                    relations.setdefault((relationship, relation), set()).add(
                        _reference(cite["url"])
                    )
            if relations:
                category = (
                    (
                        linked.get(name, {}).get("category")
                        or TECHNOLOGY_CATEGORY.get(name, "Technology")
                    )
                    if key == "technology_stack"
                    else "Public website"
                )
                technology.append(
                    {
                        "name": name,
                        "category": category,
                        **(
                            {"category_id": category_id}
                            if (category_id := canonical_category(category))
                            else {}
                        ),
                        "signals": [
                            {
                                "relationship": relationship,
                                "relation": relation,
                                "evidence_ids": sorted(ids),
                            }
                            for (relationship, relation), ids in sorted(relations.items())
                        ],
                    }
                )
    hubspot = []
    for key, label in _HUBSPOT.items():
        field = fields.get(key)
        if field is None or field["value"] is None:
            continue
        status = (
            "mapping"
            if key in _MAPPED
            else "candidate"
            if key in profile["fields"]
            and any(
                spec.key == key and spec.hubspot in profile["hubspot"]["properties"]
                for spec in specs
            )
            else "review"
        )
        if field["status"] == "estimated":
            # An approximate figure is never offered to the CRM as exact.
            status = "review"
        hubspot.append(
            {
                "property": label,
                "value": field["value"],
                "status": status,
                "field": key,
                **({"estimate": True} if field["status"] == "estimated" else {}),
            }
        )
    return {
        "company": company or domain,
        "domain": domain,
        **({"identity_method": "official_fallback"} if fallback else {}),
        "classification": classification,
        "technology": sorted(technology, key=lambda row: (row["category"], row["name"])),
        **({"offerings": offer_rows} if offer_rows else {}),
        **(
            {"offering_research": profile["offering_research"]}
            if "offering_research" in profile
            else {}
        ),
        "hubspot": hubspot,
        "signal_coverage": {kind: len(items) for kind, items in profile["signals"].items()},
        **(
            {"technology_coverage": _technology_coverage(profile["technology_coverage"])}
            if "technology_coverage" in profile
            else {}
        ),
        "sales_brief": sales.briefing(fields, offer_rows, sales_signals, seller),
        **({"coverage": profile["coverage"]} if "coverage" in profile else {}),
        **({"research": profile["research"]} if "research" in profile else {}),
        "fields": fields,
        "evidence": [evidence[key] for key in sorted(evidence)],
    }


def _technology_coverage(report: dict) -> dict:
    """The coverage report with every source keyed to its evidence reference."""

    def keyed(source: dict) -> dict:
        return {"evidence_id": field_report.evidence_id(source["url"]), **source}

    return {
        **report,
        "categories": [
            {
                **row,
                "technologies": [
                    {**item, "sources": [keyed(source) for source in item["sources"]]}
                    for item in row["technologies"]
                ],
                "mentions": [keyed(source) for source in row["mentions"]],
            }
            for row in report["categories"]
        ],
    }


_COVERAGE_WORDS = {
    "named": "named",
    "category_only": "category mentioned, no product named",
    "searched_not_found": "searched, not found",
    "not_scanned": "not scanned",
}


def _coverage_lines(report: dict, cite) -> list[str]:
    basis = report["basis"]
    scanned = ", ".join(
        f"{count} {label}"
        for label, count in (
            ("official pages", basis["official"]),
            ("job postings", basis["jobs"]),
            ("filings", basis["filing"]),
            ("news items", basis["news"]),
            ("other pages", basis["external"]),
            ("pages scanned for website markup", basis["website_markup"]),
        )
        if count
    )
    lines = ["", "## Technology coverage", "", f"Scanned: {scanned or 'nothing'}."]
    quiet = {"searched_not_found": [], "not_scanned": []}
    for row in report["categories"]:
        if row["status"] in quiet:
            quiet[row["status"]].append(row["label"])
            continue
        lines.append(f"- {row['label']}: {_COVERAGE_WORDS[row['status']]}")
        for item in row["technologies"]:
            lines.append(f"  - {item['name']}")
            cite(
                "Technology coverage",
                item["name"],
                {field_report.evidence_id(s["url"]) for s in item["sources"]},
            )
        if row["status"] == "category_only":
            terms = sorted({" ".join(s["term"].split()) for s in row["mentions"]})
            lines.append(f"  Terms: {', '.join(terms)}")
            cite(
                "Technology coverage",
                f"{row['label']} (category mentioned)",
                {field_report.evidence_id(s["url"]) for s in row["mentions"]},
            )
    for status, labels in quiet.items():
        if labels:
            lines.append(f"- {_COVERAGE_WORDS[status].capitalize()}: {', '.join(labels)}")
    return lines


# The page a person reads names no evidence: its source references (opaque
# digests that join a line to the analyst export and to the saved pages)
# are written to this file beside it, one entry per cited statement.
SOURCES_DOCUMENT = "company-sources.md"


def markdown(
    specs: list[FieldSpec], profile: dict[str, Any], company: str | None, publication: dict
) -> str:
    return _render(specs, profile, company, publication)[0]


def sources_markdown(
    specs: list[FieldSpec],
    profile: dict[str, Any],
    company: str | None,
    publication: dict,
    pages: dict[str, dict],
) -> str:
    """Where each statement of the company page comes from: the saved pages,
    linked by path (``pages/<url path>-<reference>.txt``), and otherwise the
    reference the evidence export carries."""
    citations = _render(specs, profile, company, publication)[1]
    lines = [
        "# GTM company sources",
        "",
        "Where each statement in [company-context.md](company-context.md) comes from. "
        "Saved pages are under `pages/`; a reference without a page is a filing, "
        "registry or other document in the evidence export.",
    ]
    section = None
    for heading, label, refs in citations:
        if heading != section:
            lines.extend(["", f"## {heading}", ""])
            section = heading
        links = [
            f"[{file}](pages/{file})"
            if (page := pages.get(ref)) and (file := web_archive.page_file(ref, page["url"]))
            else f"reference {ref}"
            for ref in sorted(refs)
        ]
        lines.append(f"- {label}: {', '.join(links)}")
    if not citations:
        lines.extend(["", "No statement on the company page cites a source yet."])
    return "\n".join(lines) + "\n"


def _render(
    specs: list[FieldSpec], profile: dict[str, Any], company: str | None, publication: dict
) -> tuple[str, list[tuple[str, str, set[str]]]]:
    citations: list[tuple[str, str, set[str]]] = []

    def cite(heading: str, label: str, refs) -> None:
        if refs := set(refs):
            citations.append((heading, " ".join(str(label).split())[:160], refs))

    # The display label comes from the source's operator-owned configuration.
    # Normalize it to one Markdown-safe line.
    label = words(company or "").strip()
    official = host(profile["website"])
    lines = ["# GTM company context", "", f"Company domain: {official}"]
    if (profile["identity"].get("selected") or {}).get("fallback_url"):
        lines.append("Identity source: operator-supplied official fallback")
    if label:
        lines.append(f"Configured company: {label}")
    described = publication.get("enrichment") or {}
    if described.get("confidence") == "low":
        lines.append(f"Confidence: low ({described.get('confidence_reason') or 'little was read'})")
    activity = publication["fields"].get("business_activities", {})
    overview = activity.get("detail", {}).get("summary")
    if overview:
        lines.extend(["", f"**What they do.** {overview}"])
        statements = activity["detail"]["statements"]
        refs = (ref for item in statements for ref in item["evidence_ids"])
        cite("What they do", "Overview", refs)
    classification = profile.get("classification")
    naics_entry = publication["fields"].get("naics_code") or {}
    if naics_entry.get("status") == "manual":
        classification = naics_classification(naics_entry["value"], "manual")
    if classification:
        stated = " (set manually)" if classification["source"] == "manual" else ""
        if classification["source"] == "registry":
            basis = (classification.get("basis") or [{}])[0]
            named = f" {basis['sic_title']}" if basis.get("sic_title") else ""
            stated = f" (from the SEC's industry code, SIC {basis.get('sic')}{named})"
        elif classification["source"] in {"inferred", "proposed"}:
            score = (classification.get("confidence") or {}).get("industry")
            band = classification.get("confidence_label")
            band = f"{band} confidence, " if band else "confidence "
            read = {
                "reference": "Wikidata's and Wikipedia's descriptions",
                "answer": "what the company's indexed pages and reference works say it does",
            }.get(str(classification.get("method")), "the company's own descriptions")
            stated = f" (inferred from {read}; {band}{score})"
        lines.append(
            f"NAICS {classification['edition']}: {classification['code']} · "
            f"{classification['industry']}{stated}"
        )
        if classification["sub_industry"]:
            lines.append(f"Sub-industry: {classification['sub_industry']}")
    lines.extend(["", "## Sourced facts and research signals", ""])
    named_technology = set()
    for spec in specs:
        entry = publication["fields"][spec.key]
        if entry["status"] not in {"observed", "derived", "inferred", "estimated", "manual"}:
            continue
        if spec.key in {"name", "domain", "website", "industry", "industry_group", "naics_code"}:
            continue
        if spec.key in {"about", "description"} and overview == entry["value"]:
            continue
        values = entry["value"] if spec.multiple else [entry["value"]]
        if values is None or values == [None] or not values:
            continue
        if spec.key in {"technology_stack", "web_technologies"}:
            named_technology.update(value for value in values if isinstance(value, str))
        # The names and excerpts of publishers never become context; the
        # field's references go to the sources file.
        field_label = spec.key.replace("_", " ").capitalize()
        safely_rendered = ", ".join(" ".join(str(value).split()) for value in values)
        status = {"manual": "set manually"}.get(entry["status"], entry["status"])
        if estimate := entry.get("estimate"):
            status = f"estimate; the company states {estimate['stated']}"
        if (entry.get("manual") or {}).get("outcome") == "superseded":
            status = f"{status}; replaces a manual value"
        lines.append(f"- {field_label} ({status}): {safely_rendered}")
        cite("Sourced facts and research signals", field_label, entry["evidence_ids"])
    if categories := technology_labels(named_technology):
        lines.extend(["", "## Technology categories", ""])
        lines.extend(f"- {category}" for category in categories)
    if enriched := publication.get("enrichment", {}).get("fields"):
        lines.extend(["", "## Grounded company descriptions", ""])
        for field in enriched:
            field_label = field.replace("_", " ").capitalize()
            entry = publication["fields"][field]
            low = (
                f" (low confidence: {entry['confidence_reason']})"
                if entry.get("confidence_label") == "low" and entry.get("confidence_reason")
                else ""
            )
            lines.extend([f"### {field_label}{low}", ""])
            for item in entry["detail"]["statements"]:
                lines.append(f"- {item['text']}")
                heading = f"Grounded company descriptions: {field_label}"
                cite(heading, item["text"], item["evidence_ids"])
            lines.append("")
    brief = publication.get("sales_brief", {})
    if brief.get("signals") or brief.get("questions"):
        lines.extend(["", "## Sales briefing", ""])
        for item in brief.get("signals", ()):
            lines.append(f"- {item['date']} · {item['text']}")
            cite("Sales briefing", f"{item['date']} · {item['text']}", item["evidence_ids"])
        for item in brief.get("questions", ()):
            lines.append(f"- Discovery question: {item['text']}")
            cite("Sales briefing", f"Discovery question: {item['text']}", item["evidence_ids"])
    if offers := publication.get("offerings"):
        lines.extend(["", "## Products and services", ""])
        labels = {
            "provider": "Company offering",
            "implementation_partner": "Implementation partner",
        }
        for offer in offers:
            lines.append(f"- **{offer['name']}** · {labels[offer['role']]}")
            for key, offer_label in (
                ("capabilities", "Capabilities"),
                ("buyers", "Buyers"),
                ("delivery", "Delivery"),
                ("support", "Support"),
            ):
                if entries := offer.get(key):
                    lines.append(f"  {offer_label}: {', '.join(row['value'] for row in entries)}")
            cite("Products and services", offer["name"], offer["evidence_ids"])
    if "technology_coverage" in profile:
        lines.extend(_coverage_lines(profile["technology_coverage"], cite))
    lines.extend(["", "## Coverage", ""])
    for kind, entries in profile["signals"].items():
        lines.append(f"- {kind.capitalize()} documents meeting the signal window: {len(entries)}")
    for status, count in sorted(profile["field_status_counts"].items()):
        lines.append(f"- {status.capitalize()} research fields: {count}")
    dated = [
        (kind, date, _reference(item["url"]))
        for kind, items in profile["signals"].items()
        for item in items
        if (date := date_value(item["published"]))
    ]
    if dated:
        lines.extend(["", "## Dated signals", ""])
        for kind, date, ref in sorted(dated, key=lambda row: (row[1], row[2]), reverse=True):
            lines.append(f"- {date} {kind}")
            cite("Dated signals", f"{date} {kind}", [ref])
    if citations:
        lines.extend(["", f"Sources for each statement: [{SOURCES_DOCUMENT}]({SOURCES_DOCUMENT})"])
    return "\n".join(lines) + "\n", citations
