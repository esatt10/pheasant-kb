"""Public registry lookups bounded to an already verified company website."""

from __future__ import annotations

import base64
import csv
import hashlib
import json
import math
import os
import re
import time
from calendar import monthrange
from collections import defaultdict
from datetime import date
from pathlib import Path
from threading import BoundedSemaphore, Lock
from urllib.parse import quote, urlencode, urlsplit
from xml.etree import ElementTree

from pheasant_gtm import sources
from pheasant_gtm.catalog import Acquisition, now_iso
from pheasant_gtm.evidence import name_key
from pheasant_gtm.guard import suspicious
from pheasant_gtm.robots import AGENT
from pheasant_gtm.runtime import parse_in_sandbox

_IDS = {"P1278": "lei", "P5531": "cik", "P1297": "ein", "P2622": "companies_house"}
_REVENUE = (
    ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
    ("us-gaap", "Revenues"),
    ("ifrs-full", "Revenue"),
)
_SEC_FORMS = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}
_SEC_CONTACT = "PHEASANT_GTM_SEC_USER_AGENT"
# Wikimedia throttles a bare product name with HTTP 429 and asks automated
# clients for a "name/version (details)" agent, ideally with a contact. The
# contact is the operator's to give; nothing else's contact is reused here.
_REGISTRY_CONTACT = "PHEASANT_GTM_REGISTRY_CONTACT"
_REGISTRY_AGENT = f"{AGENT}/1.0 (public registry lookup for company research)"
_CH_KEY = "PHEASANT_GTM_COMPANIES_HOUSE_API_KEY"
_IRS_BMF = "PHEASANT_GTM_IRS_EO_BMF"
_IRS_990 = "PHEASANT_GTM_IRS_990_DIRECTORY"
_IRS_990_URL = "https://www.irs.gov/charities-non-profits/form-990-series-downloads"
_REGISTRY_HOSTS = {
    "edgar": "data.sec.gov",
    "edgar_revenue": "data.sec.gov",
    "gleif": "api.gleif.org",
    "companies_house": "api.company-information.service.gov.uk",
    "wikidata_search": "query.wikidata.org",
    "wikidata": "www.wikidata.org",
    "wikidata_labels": "www.wikidata.org",
    "wikipedia": "en.wikipedia.org",
}
#: Statements of a Wikidata item kept in its reference document, as items
#: (named through `_labels_task`) and the most of each: what the company
#: offers (P1056 product or material produced or service provided) and its
#: industry (P452). Its official websites (P856) are kept as written.
_ITEM_STATEMENTS = (
    ("products or services", "product_ids", "P1056", 12),
    ("industry", "industry_ids", "P452", 8),
)
OFFICIAL_WEBSITES = 8
#: How much of a Wikipedia article a company keeps: its lead and the sections
#: before the reference matter, which is where an article says what a company
#: does, where, and for whom.
WIKIPEDIA_CHARS = 24_000
_WIKIPEDIA_TAIL = re.compile(
    r"\n\s*(?:See also|References|Notes|Footnotes|Citations|Bibliography|"
    r"Further reading|External links)\s*\n"
)
_SEC_PACING = Lock()
#: The Wikidata Query Service runs a SPARQL query per call and limits how many
#: one client runs at once; a catalog researching sixteen companies in one
#: process asked it sixteen at a time and was refused or timed out. At most
#: this many run together from a process; the rest wait their turn.
_SPARQL_SLOTS = BoundedSemaphore(2)
#: A registry read that failed for a reason that passes (rate limited, a
#: server error, a timeout) is asked again this many times, after
#: ``Retry-After`` or a growing wait, before it is recorded as unavailable.
REGISTRY_RETRIES = 2
_RETRY_WAIT = (20.0, 60.0)
_RETRY_CAP = 110.0
_next_sec_read = 0.0


def identifier(kind: str, raw: object) -> str | None:
    if not isinstance(raw, (str, int)) or isinstance(raw, bool):
        return None
    value = str(raw).strip().upper()
    if kind == "lei" and re.fullmatch(r"[A-Z0-9]{18}[0-9]{2}", value):
        return value
    if kind == "cik" and re.fullmatch(r"[0-9]{1,10}", value) and int(value):
        return value.zfill(10)
    if kind == "ein" and re.fullmatch(r"[0-9]{2}-?[0-9]{7}", value):
        return value.replace("-", "")
    if kind == "companies_house" and re.fullmatch(r"[A-Z0-9]{8}", value):
        return value
    return None


def _facts(values: dict, *, basis: str = "disclosed") -> list[dict]:
    return [
        {"field": field, "value": value, "path": path, "basis": basis}
        for field, (value, path) in values.items()
        if type(value) in {str, int, float, bool}
        and value != ""
        and (not isinstance(value, float) or math.isfinite(value))
        and not suspicious(str(value))
        and len(str(value)) <= 300
    ]


def _claims(entity: dict, prop: str):
    # Retain normal and preferred claims. Deprecated statements are not evidence.
    for claim in entity.get("claims", {}).get(prop, [])[:25]:
        if claim.get("rank") != "deprecated":
            yield claim.get("mainsnak", {}).get("datavalue", {}).get("value")


def _domain(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return sources.host(sources.url(value))
    except ValueError:
        return None


def _item_ids(entity: dict, prop: str) -> list[str]:
    return list(
        dict.fromkeys(
            value["id"]
            for value in _claims(entity, prop)
            if isinstance(value, dict)
            and isinstance(value.get("id"), str)
            and re.fullmatch(r"Q[1-9][0-9]{0,11}", value["id"])
        )
    )


def _labels(packet: dict) -> dict[str, str]:
    labels = {}
    for key, entity in list(packet.get("entities", {}).items())[:50]:
        label = (entity.get("labels", {}).get("en") or {}).get("value")
        if (
            re.fullmatch(r"Q[1-9][0-9]{0,11}", key)
            and isinstance(label, str)
            and 0 < len(label) <= 120
            and not suspicious(label)
        ):
            labels[key] = label
    return labels


def _wikidata_entities(packet: dict, domain: str) -> list[dict]:
    result = []
    for key, entity in list(packet.get("entities", {}).items())[:8]:
        if not re.fullmatch(r"Q[1-9][0-9]{0,11}", key):
            continue
        if not any(_domain(site) == domain for site in _claims(entity, "P856")):
            continue
        ids = {}
        conflicts = []
        for prop, kind in _IDS.items():
            options = sorted(
                {value for raw in _claims(entity, prop) if (value := identifier(kind, raw))}
            )
            if len(options) == 1:
                ids[kind] = options[0]
            elif options:
                conflicts.append({"identifier": kind, "values": options})
        # A Wikidata label is an operating label. Keep its description as a cited lead.
        description = entity.get("descriptions", {}).get("en", {}).get("value")
        label = entity.get("labels", {}).get("en", {}).get("value")
        aliases = [
            row["value"][:200]
            for row in (entity.get("aliases", {}).get("en") or [])[:20]
            if isinstance(row, dict) and isinstance(row.get("value"), str)
        ]
        article = entity.get("sitelinks", {}).get("enwiki", {}).get("title")
        websites = [
            site[:300]
            for site in _claims(entity, "P856")
            if isinstance(site, str) and _domain(site) and not suspicious(site)
        ][:OFFICIAL_WEBSITES]
        statements = {
            key: named[:limit]
            for _, key, prop, limit in _ITEM_STATEMENTS
            if (named := _item_ids(entity, prop))
        }
        result.append(
            {
                "qid": key,
                **({"label": label[:200]} if isinstance(label, str) and label else {}),
                **({"aliases": aliases} if aliases else {}),
                **({"wikipedia": article[:300]} if isinstance(article, str) and article else {}),
                **({"official_websites": websites} if websites else {}),
                **statements,
                "ids": ids,
                "identifier_conflicts": conflicts,
                "facts": _facts(
                    {"about": (description, "/descriptions/en/value")}, basis="third_party_stated"
                ),
            }
        )
    return result


def _wikipedia(packet: dict) -> dict:
    pages = (packet.get("query") or {}).get("pages") or []
    page = pages[0] if pages and isinstance(pages[0], dict) else {}
    text, title = page.get("extract"), page.get("title")
    if page.get("missing") or not isinstance(text, str) or not isinstance(title, str):
        return {}
    if tail := _WIKIPEDIA_TAIL.search(text):
        text = text[: tail.start()]
    text = re.sub(r"\n{3,}", "\n\n", text).strip()[:WIKIPEDIA_CHARS]
    return {"article": {"title": title[:300], "text": text}} if text else {}


def _edgar(packet: dict, expected: str) -> dict:
    if identifier("cik", packet.get("cik")) != expected:
        raise ValueError("EDGAR record CIK did not match")
    address = packet.get("addresses", {}).get("business") or {}
    fields = {
        "legal_name": (packet.get("name"), "/name"),
        "industry": (packet.get("sicDescription"), "/sicDescription"),
        "address": (address.get("street1"), "/addresses/business/street1"),
        "city": (address.get("city"), "/addresses/business/city"),
    }
    # EDGAR codes a foreign country as a state ("L2" is Ireland) and keeps a
    # foreign postal code in short form ("D2"), so outside the US neither is
    # read; the company's own site and GLEIF state both in full.
    code = address.get("stateOrCountry")
    foreign = address.get("isForeignLocation") == 1 or not (
        isinstance(code, str) and re.fullmatch(r"[A-Z]{2}", code)
    )
    if not foreign:
        fields["region"] = (code, "/addresses/business/stateOrCountry")
        fields["postal_code"] = (address.get("zipCode"), "/addresses/business/zipCode")
    elif address.get("foreignStateTerritory"):
        fields["region"] = (
            address["foreignStateTerritory"],
            "/addresses/business/foreignStateTerritory",
        )
    listings = packet.get("exchanges") or []
    tickers = packet.get("tickers") or []
    if listings and tickers:
        fields["is_public"] = (True, "/exchanges")
        if len(tickers) == 1:
            fields["ticker"] = (tickers[0], "/tickers/0")
    return {
        "facts": _facts(fields),
        "former_names": [
            row["name"][:200]
            for row in packet.get("formerNames", [])[:15]
            if isinstance(row.get("name"), str) and not suspicious(row["name"])
        ],
        "identifiers": {"cik": expected},
        "sic": sources.clean(packet.get("sic"), 8) or None,
        "jurisdiction": sources.clean(packet.get("stateOfIncorporation"), 40) or None,
    }


def _edgar_revenue(packet: dict, expected: str, as_of: str) -> dict:
    if identifier("cik", packet.get("cik")) != expected:
        raise ValueError("EDGAR financial record CIK did not match")
    choices = []
    fiscal_years: dict[str, list[tuple[str, str, int, int]]] = defaultdict(list)
    for unit, rows in packet.get("units", {}).items():
        if not re.fullmatch(r"[A-Z]{3}", unit):
            continue
        for index, row in enumerate(rows[:2500]):
            start = sources.date_value(row.get("start"))
            end = sources.date_value(row.get("end"))
            filed = sources.date_value(row.get("filed"))
            if not start or not end or not filed or not start < end <= filed <= as_of:
                continue
            if row.get("form") not in _SEC_FORMS or type(row.get("val")) not in {int, float}:
                continue
            if 350 <= (date.fromisoformat(end) - date.fromisoformat(start)).days <= 380:
                choices.append((end, filed, unit, index, row["val"]))
                year = row.get("fy")
                if (
                    row.get("fp") == "FY"
                    and type(year) is int
                    and int(end[:4]) - 1 <= year <= int(end[:4])
                    and (date.fromisoformat(filed) - date.fromisoformat(end)).days <= 180
                ):
                    fiscal_years[end].append((filed, unit, index, year))
    if not choices:
        return {"facts": []}
    end, filed, currency, index, amount = max(choices)
    simultaneous = {(row[2], row[4]) for row in choices if row[:2] == (end, filed)}
    if len(simultaneous) != 1:
        return {"facts": [], "financial_conflict": True}
    path = f"/units/{currency}/{index}"
    facts = _facts(
        {
            "annual_revenue": (amount, f"{path}/val"),
            "revenue_currency": (currency, f"/units/{currency}"),
        }
    )
    for fact in facts:
        fact.update(published=filed, period_end=end, currency=currency)
    labels = fiscal_years[end]
    if labels and len({row[3] for row in labels}) == 1:
        label_filed, label_currency, label_index, year = min(labels)
        facts.append(
            {
                "field": "revenue_fiscal_year",
                "value": year,
                "path": f"/units/{label_currency}/{label_index}/fy",
                "basis": "disclosed",
                "published": label_filed,
                "period_end": end,
                "currency": currency,
            }
        )
    return {"facts": facts}


def _gleif(packet: dict, expected: str) -> dict:
    record = packet.get("data", {}).get("attributes", {})
    if identifier("lei", record.get("lei")) != expected:
        raise ValueError("GLEIF record LEI did not match")
    entity = record.get("entity") or {}
    address = entity.get("headquartersAddress") or {}
    lines = address.get("addressLines") or []
    care_of_address = any(
        isinstance(line, str) and re.match(r"\s*(?:c\s*/\s*o|care of)\b", line, re.I)
        for line in lines
    )
    fields = {
        "legal_name": (entity.get("legalName", {}).get("name"), "/entity/legalName/name"),
        "address": (lines[0] if lines else None, "/entity/headquartersAddress/addressLines/0"),
        "city": (address.get("city"), "/entity/headquartersAddress/city"),
        "region": (address.get("region"), "/entity/headquartersAddress/region"),
        "postal_code": (address.get("postalCode"), "/entity/headquartersAddress/postalCode"),
    }
    status = sources.clean(record.get("registration", {}).get("status"), 32)
    return {
        "facts": _facts(
            {field: (value, "/data/attributes" + path) for field, (value, path) in fields.items()},
            basis="third_party_stated",
        ),
        "registration_status": status or None,
        **({"headquarters_address_basis": "care_of"} if care_of_address else {}),
        "former_names": [
            row["name"][:200]
            for row in entity.get("otherNames", [])[:15]
            if row.get("type") == "PREVIOUS_LEGAL_NAME"
            and isinstance(row.get("name"), str)
            and not suspicious(row["name"])
        ],
        "identifiers": {"lei": expected},
        "jurisdiction": sources.clean(entity.get("jurisdiction"), 40) or None,
    }


def _companies_house(packet: dict, expected: str) -> dict:
    if identifier("companies_house", packet.get("company_number")) != expected:
        raise ValueError("Companies House number did not match")
    return {
        "facts": _facts({"legal_name": (packet.get("company_name"), "/company_name")}),
        "identifiers": {"companies_house": expected},
        "jurisdiction": sources.clean(packet.get("jurisdiction"), 40) or None,
        "registration_status": sources.clean(packet.get("company_status"), 40) or None,
        "former_names": [
            row["name"][:200]
            for row in packet.get("previous_company_names", [])[:15]
            if isinstance(row.get("name"), str) and not suspicious(row["name"])
        ],
    }


def _irs_return(body: str, expected: str, as_of: str) -> dict:
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", body, re.I):
        raise ValueError("unsupported IRS XML declaration")
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError as exc:
        raise ValueError("malformed IRS Form 990 XML") from exc
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    header = "ReturnHeader"
    form = "ReturnData/IRS990"
    if identifier("ein", root.findtext(f"{header}/Filer/EIN")) != expected:
        raise ValueError("IRS Form 990 EIN did not match")
    if root.find(form) is None or root.findtext(f"{header}/ReturnTypeCd") != "990":
        raise ValueError("IRS XML is not a full Form 990")
    start = sources.date_value(root.findtext(f"{header}/TaxPeriodBeginDt"))
    end = sources.date_value(root.findtext(f"{header}/TaxPeriodEndDt"))
    filed = sources.date_value(root.findtext(f"{header}/ReturnTs"))
    if not start or not end or not filed or not start < end <= filed <= as_of:
        return {"facts": []}
    if not 350 <= (date.fromisoformat(end) - date.fromisoformat(start)).days <= 380:
        return {"facts": []}
    revenue_path = f"{form}/CYTotalRevenueAmt"
    amount = root.findtext(revenue_path, "")
    year_path = f"{header}/TaxYr"
    tax_year = root.findtext(year_path, "")
    values = {
        "legal_name": (
            root.findtext(f"{header}/Filer/BusinessName/BusinessNameLine1Txt"),
            f"/Return/{header}/Filer/BusinessName/BusinessNameLine1Txt",
        ),
    }
    if re.fullmatch(r"-?[0-9]{1,18}", amount) and re.fullmatch(r"20[0-9]{2}", tax_year):
        values.update(
            annual_revenue=(int(amount), f"/Return/{revenue_path}"),
            revenue_currency=("USD", "/Return/ReturnData/IRS990"),
            revenue_fiscal_year=(int(tax_year), f"/Return/{year_path}"),
        )
    facts = _facts(values)
    for fact in facts:
        fact.update(published=filed, period_end=end)
        if fact["field"].startswith(("annual_revenue", "revenue_")):
            fact["currency"] = "USD"
    return {"facts": facts, "identifiers": {"ein": expected}}


def parse(body: str, source: str, expected: str, as_of: str) -> dict:
    if source == "irs_990":
        return _irs_return(body, expected, as_of)
    packet = json.loads(body)
    if source == "wikidata_search":
        ids = []
        for row in packet.get("results", {}).get("bindings", [])[:16]:
            item = row.get("item", {}).get("value", "")
            if isinstance(item, str) and re.fullmatch(
                r"https?://www\.wikidata\.org/entity/Q[1-9][0-9]{0,11}", item
            ):
                ids.append(item.rsplit("/", 1)[-1])
        # In the order asked for: most Wikipedia articles first, so a parent
        # company comes before the products and subsidiaries sharing its site.
        return {"ids": list(dict.fromkeys(ids))[:8]}
    if source == "wikidata":
        return {"items": _wikidata_entities(packet, expected)}
    if source == "wikidata_labels":
        return {"labels": _labels(packet)}
    if source == "wikipedia":
        return _wikipedia(packet)
    if source == "edgar":
        return _edgar(packet, expected)
    if source == "edgar_revenue":
        return _edgar_revenue(packet, expected, as_of)
    if source == "gleif":
        return _gleif(packet, expected)
    if source == "companies_house":
        return _companies_house(packet, expected)
    raise ValueError("unknown registry")


def _irs_file(path: Path, expected: str, as_of: str) -> dict:
    if not path.is_file() or path.stat().st_size > 128_000_000:
        raise ValueError("IRS snapshot unavailable or exceeds the size limit")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        for row in rows:
            if identifier("ein", row.get("EIN")) != expected:
                continue
            subsection = str(row.get("SUBSECTION", "")).strip().lstrip("0")
            tax_status = (
                f"501(c)({subsection})"
                if re.fullmatch(r"[0-9]{1,2}", subsection) and 1 <= int(subsection) <= 29
                else None
            )
            facts = _facts(
                {
                    "legal_name": (row.get("NAME"), "NAME"),
                    "tax_status": (tax_status, "SUBSECTION"),
                    "ntee_code": (row.get("NTEE_CD"), "NTEE_CD"),
                    "address": (row.get("STREET"), "STREET"),
                    "city": (row.get("CITY"), "CITY"),
                    "region": (row.get("STATE"), "STATE"),
                    "postal_code": (row.get("ZIP"), "ZIP"),
                },
                basis="third_party_stated",
            )
            period = row.get("TAX_PERIOD") or ""
            amount = row.get("REVENUE_AMT") or ""
            if re.fullmatch(r"[12][0-9]{3}(0[1-9]|1[0-2])", period) and re.fullmatch(
                r"-?[0-9]{1,14}", amount
            ):
                year, month = int(period[:4]), int(period[4:])
                end = date(year, month, monthrange(year, month)[1]).isoformat()
                if end <= as_of and int(amount):
                    revenue = _facts(
                        {
                            "annual_revenue": (int(amount), "REVENUE_AMT"),
                            "revenue_fiscal_year": (year, "TAX_PERIOD"),
                        },
                        basis="third_party_stated",
                    )
                    for fact in revenue:
                        fact.update(period_end=end, currency="USD")
                    facts.extend(revenue)
            return {
                "facts": facts,
                "identifiers": {"ein": expected},
                "registration_status": sources.clean(row.get("STATUS"), 12) or None,
            }
    return {"facts": []}


def _task(source: str, expected: str, target: str) -> dict:
    return {"source": source, "expected": expected, "url": target, "status": "pending"}


def _crosswalk_task(domain: str) -> dict:
    websites = [
        f"<{scheme}://{prefix}{domain}{slash}>"
        for scheme in ("https", "http")
        for prefix in ("", "www.")
        for slash in ("", "/")
    ]
    query = "SELECT DISTINCT ?item WHERE { VALUES ?site { " + " ".join(websites) + " } "
    query += "?item wdt:P856 ?site . OPTIONAL { ?item wikibase:sitelinks ?links } } "
    query += "ORDER BY DESC(?links) LIMIT 8"
    target = "https://query.wikidata.org/sparql?" + urlencode({"query": query, "format": "json"})
    return _task("wikidata_search", domain, target)


def _wikidata_task(domain: str, ids: list[str]) -> dict:
    query = urlencode(
        {
            "action": "wbgetentities",
            "format": "json",
            "ids": "|".join(ids),
            "props": "aliases|claims|descriptions|labels|sitelinks",
            "languages": "en",
            "sitefilter": "enwiki",
        }
    )
    return _task("wikidata", domain, "https://www.wikidata.org/w/api.php?" + query)


def _labels_task(ids: list[str]) -> dict:
    query = urlencode(
        {
            "action": "wbgetentities",
            "format": "json",
            "ids": "|".join(ids[:50]),
            "props": "labels",
            "languages": "en",
        }
    )
    return _task("wikidata_labels", "", "https://www.wikidata.org/w/api.php?" + query)


def _statements(item: dict, labels: dict[str, str]) -> list[str]:
    """What a Wikidata item states about the company beyond its identifiers,
    as lines of its reference document: the items it names that have an
    English label, and its official websites."""

    lines = []
    for title, key, _, _ in _ITEM_STATEMENTS:
        if named := list(dict.fromkeys(labels[q] for q in item.get(key, ()) if q in labels)):
            lines.append(f"{title} (Wikidata): " + "; ".join(named))
    if sites := item.get("official_websites"):
        lines.append("official websites (Wikidata): " + ", ".join(sites))
    return lines


def _wikipedia_task(title: str) -> dict:
    query = urlencode(
        {
            "action": "query",
            "format": "json",
            "formatversion": "2",
            "prop": "extracts",
            "explaintext": "1",
            "exsectionformat": "plain",
            "redirects": "1",
            "titles": title,
        }
    )
    return _task("wikipedia", title, "https://en.wikipedia.org/w/api.php?" + query)


def _site_ids(organizations: list[dict]) -> dict[str, set[str]]:
    ids: dict[str, set[str]] = defaultdict(set)
    for node in organizations:
        for kind, raw in (("lei", node.get("leiCode")), ("cik", node.get("cik"))):
            if value := identifier(kind, raw):
                ids[kind].add(value)
        for raw in (
            node.get("identifier", [])
            if isinstance(node.get("identifier"), list)
            else [node.get("identifier")]
        ):
            if not isinstance(raw, dict):
                continue
            key = str(raw.get("propertyID", "")).casefold().replace(" ", "_")
            if key in {"cik", "lei", "ein", "companies_house"} and (
                value := identifier(key, raw.get("value"))
            ):
                ids[key].add(value)
        tax_id = node.get("taxID")
        if isinstance(tax_id, str) and re.fullmatch(r"\d{2}-\d{7}", tax_id):
            ids["ein"].add(tax_id.replace("-", ""))
        links = node.get("sameAs") or []
        if isinstance(links, str):
            links = [links]
        if isinstance(links, list):
            for link in links[:20]:
                if isinstance(link, str) and (
                    match := re.fullmatch(
                        r"https://(?:www\.)?wikidata\.org/(?:wiki|entity)/(Q[1-9][0-9]{0,11})/?",
                        link,
                    )
                ):
                    ids["wikidata"].add(match[1])
    return ids


def _entity_ids(items: list[dict]) -> dict[str, set[str]] | None:
    if not items:
        return {}
    connected = {0}
    while True:
        shared = {item for index in connected for item in items[index]["ids"].items()}
        added = {i for i, item in enumerate(items) if shared.intersection(item["ids"].items())}
        if added <= connected:
            break
        connected.update(added)
    if len(connected) != len(items):
        return None
    ids: dict[str, set[str]] = defaultdict(set)
    for item in items:
        for key, value in item["ids"].items():
            ids[key].add(value)
        for conflict in item["identifier_conflicts"]:
            ids[conflict["identifier"]].update(conflict["values"])
    return ids


def _followups(state: dict, items: list[dict]) -> None:
    crosswalk = _entity_ids(items)
    if crosswalk is None:
        state["identity_conflicts"].append({"wikidata_items": [item["qid"] for item in items]})
    ids = {kind: set(values) for kind, values in state["seed_ids"].items()}
    for kind, options in (crosswalk or {}).items():
        ids.setdefault(kind, set()).update(options)
    for kind, values in ids.items():
        if len(values) != 1:
            state["identity_conflicts"].append({"identifier": kind, "values": sorted(values)})
        else:
            state["identifiers"][kind] = next(iter(values))
    if cik := state["identifiers"].get("cik"):
        state["tasks"].append(
            _task("edgar", cik, f"https://data.sec.gov/submissions/CIK{cik}.json")
        )
    if lei := state["identifiers"].get("lei"):
        state["tasks"].append(
            _task("gleif", lei, f"https://api.gleif.org/api/v1/lei-records/{lei}")
        )
    if number := state["identifiers"].get("companies_house"):
        target = f"https://api.company-information.service.gov.uk/company/{number}"
        state["tasks"].append(_task("companies_house", number, target))
    if ein := state["identifiers"].get("ein"):
        state["tasks"].append(_task("irs_990", ein, _IRS_990_URL))
        state["tasks"].append(
            _task(
                "irs_eo_bmf",
                ein,
                "https://www.irs.gov/charities-non-profits/exempt-organizations-business-master-file-extract-eo-bmf",
            )
        )


def _get(task: dict) -> str:
    global _next_sec_read
    source, target = task["source"], task["url"]
    parts = urlsplit(target)
    if parts.scheme != "https" or parts.netloc != _REGISTRY_HOSTS.get(source):
        raise ValueError("registry request left its configured endpoint")
    contact = os.getenv(_REGISTRY_CONTACT, "").strip()
    agent = (
        f"{_REGISTRY_AGENT[:-1]}; {contact})"
        if re.fullmatch(r"[^\r\n()]{1,120}", contact)
        else _REGISTRY_AGENT
    )
    headers = {"Accept": "application/json", "User-Agent": agent}
    if source.startswith("edgar"):
        contact = os.getenv(_SEC_CONTACT, "").strip()
        if not re.fullmatch(r"[^\r\n]{0,120}[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", contact):
            raise ValueError(f"{_SEC_CONTACT} with a contact email is required")
        headers["User-Agent"] = contact
        with _SEC_PACING:
            delay = _next_sec_read - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            _next_sec_read = time.monotonic() + 0.2
    elif source == "companies_house":
        secret = os.getenv(_CH_KEY, "")
        if not secret:
            raise ValueError(f"{_CH_KEY} is required")
        headers["Authorization"] = "Basic " + base64.b64encode((secret + ":").encode()).decode()
    # The query service runs a SPARQL query per call: a large company's
    # official-website lookup took 11 s on 2026-12-09 (caterpillar.com).
    budget = 30 if source == "wikidata_search" else 10
    if source == "wikidata_search":
        with _SPARQL_SLOTS:
            status, headers_back, body = sources._request(
                target, time.monotonic() + budget, headers
            )
    else:
        status, headers_back, body = sources._request(target, time.monotonic() + budget, headers)
    if status != 200:
        error = sources._http_error(
            status, headers_back, message=f"registry HTTP {status}", publisher_url=target
        )
        error.status = status
        raise error
    return body.decode("utf-8-sig")


def _passing(exc: BaseException) -> bool:
    """A failure a later read can get past: rate limited, a server error or a
    timeout, as opposed to a refusal or a missing record."""

    if not isinstance(exc, sources.FetchError):
        return False
    return getattr(exc, "status", None) == 429 or bool(getattr(exc, "retryable", False))


def _due(state: dict, now: float) -> dict | None:
    """The first pending task whose retry wait, if any, is over. When every
    pending task is waiting, ``state["waiting_until"]`` says until when."""

    pending = [item for item in state["tasks"] if item["status"] == "pending"]
    ready = next((item for item in pending if item.get("not_before", 0) <= now), None)
    state.pop("waiting_until", None)
    if ready is None and pending:
        state["waiting_until"] = min(item["not_before"] for item in pending)
    return ready


def _edgar_financial_task(cik: str, index: int) -> dict:
    taxonomy, name = _REVENUE[index]
    endpoint = f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/{taxonomy}/{name}.json"
    return {**_task("edgar_revenue", cik, endpoint), "concept": index}


def _fetch(state: dict, task: dict, as_of: str, now: float | None = None) -> dict:
    """Read one registry task, parse it in the sandbox and settle its status."""
    source, target = task["source"], task["url"]
    expected = task["expected"]
    packet: dict = {}
    try:
        if sources.host(target) in state["blocked"]:
            raise ValueError("registry host rate limited the run")
        if source == "irs_eo_bmf":
            snapshot = os.getenv(_IRS_BMF)
            if not snapshot:
                raise ValueError(f"{_IRS_BMF} snapshot is required")
            packet = _irs_file(Path(snapshot), expected, as_of)
        elif source == "irs_990":
            directory = os.getenv(_IRS_990)
            if not directory:
                raise ValueError(f"{_IRS_990} with public Form 990 snapshots is required")
            path = Path(directory) / f"{expected}.xml"
            if not path.is_file() or path.stat().st_size > 3_000_000:
                raise ValueError("IRS Form 990 snapshot unavailable or exceeds the size limit")
            packet = parse_in_sandbox(
                "registry",
                body=path.read_text(encoding="utf-8-sig"),
                source=source,
                expected=expected,
                as_of=as_of,
            )
        else:
            packet = parse_in_sandbox(
                "registry", body=_get(task), source=source, expected=expected, as_of=as_of
            )
        task["status"] = (
            "read"
            if any(packet.get(key) for key in ("facts", "items", "ids", "article", "labels"))
            else "empty"
        )
    except (sources.FetchError, ValueError, UnicodeError, OSError, csv.Error) as exc:
        attempts = task.get("attempts", 0)
        if _passing(exc) and attempts < REGISTRY_RETRIES:
            wait = getattr(exc, "retry_after", None) or _RETRY_WAIT[attempts]
            task.update(
                status="pending",
                attempts=attempts + 1,
                not_before=(time.time() if now is None else now) + min(max(wait, 1.0), _RETRY_CAP),
                reason=str(exc),
            )
            return packet
        task.update(
            status="unavailable",
            reason=str(exc) if not isinstance(exc, OSError) else "snapshot read failed",
        )
        if getattr(exc, "status", None) == 429:
            state["blocked"].append(sources.host(target))

    return packet


def step(
    run: dict, settings: Acquisition, organizations: list[dict], *, now: float | None = None
) -> bool:
    """Run at most one registry operation and checkpoint its bounded result.

    ``now`` is the run's clock (``workflow.advance``'s): a retry waits on it."""
    now = time.time() if now is None else now
    domain = sources.host(run["website"])
    if "registry" not in run:
        seed_ids = _site_ids(organizations)
        qids = seed_ids.pop("wikidata", set())
        if settings.registry_ids.wikidata:
            qids.add(settings.registry_ids.wikidata)
        if found := run.get("registry_identity", {}).get("qid"):
            qids.add(found)
        for kind, raw in settings.registry_ids.model_dump(exclude_none=True).items():
            if value := identifier(kind, raw):
                seed_ids[kind].add(value)
        run["registry"] = {
            "seed_ids": {key: sorted(values) for key, values in seed_ids.items()},
            "identifiers": {},
            "identity_conflicts": [],
            "records": [],
            "blocked": [],
            "tasks": [
                _wikidata_task(domain, sorted(qids)[:8]) if qids else _crosswalk_task(domain)
            ],
        }
    state = run["registry"]
    task = _due(state, now)
    if task is None:
        if until := state.get("waiting_until"):
            run["next_step_at"] = until
            return True
        return False
    source, target = task["source"], task["url"]
    expected = task["expected"]
    packet = _fetch(state, task, run["as_of"], now)
    if task["status"] == "pending":
        return True  # Asked again once its wait is over.

    if source == "wikidata_search":
        ids = packet.get("ids", [])
        if ids:
            state["tasks"].append(_wikidata_task(domain, ids))
        else:
            _followups(state, [])
    elif source == "wikidata":
        items = chosen_items(
            packet.get("items", []),
            run.get("company"),
            run.get("registry_identity", {}).get("qid"),
        )
        _followups(state, items)
        if _entity_ids(items) is not None:
            for item in items:
                _record(
                    run,
                    "wikidata",
                    "https://www.wikidata.org/wiki/" + item["qid"],
                    {**item, "statements": _statements(item, {})},
                )
            named = [
                q for item in items for _, key, _, _ in _ITEM_STATEMENTS for q in item.get(key, ())
            ]
            if named:
                state["tasks"].append(_labels_task(list(dict.fromkeys(named))))
            chosen = run.get("registry_identity", {}).get("qid")
            articles = {
                item["wikipedia"]
                for item in items
                if item.get("wikipedia") and (not chosen or item["qid"] == chosen)
            }
            if len(articles) == 1:
                state["tasks"].append(_wikipedia_task(next(iter(articles))))
    elif source == "wikidata_labels":
        if labels := packet.get("labels"):
            for record in [row for row in state["records"] if row["source"] == "wikidata"]:
                item = {key: value for key, value in record.items() if key not in _RECORD_KEYS}
                item["statements"] = _statements(item, labels)
                _record(run, "wikidata", record["url"], item)
    elif source == "wikipedia":
        if article := packet.get("article"):
            _article(run, article)
    else:
        if packet:
            _record(run, source, target, packet)
        if source == "edgar" and packet.get("identifiers"):
            state["tasks"].append(_edgar_financial_task(expected, 0))
        if (
            source == "edgar_revenue"
            and not packet.get("facts")
            and not packet.get("financial_conflict")
        ):
            index = task["concept"] + 1
            missing_concept = task["status"] == "empty" or task.get("reason") == "registry HTTP 404"
            if index < len(_REVENUE) and missing_concept:
                state["tasks"].append(_edgar_financial_task(expected, index))
    return True


def _article(run: dict, article: dict) -> None:
    """A company's Wikipedia article, reached through its Wikidata item's
    sitelink, as a cited third-party page: what a reader would check first
    when the company's own site will not answer, or says little."""
    title, text = article["title"], article["text"]
    address = "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"))
    digest = hashlib.sha256(text.encode()).hexdigest()
    observed = now_iso()
    run["registry"]["records"].append(
        {
            "source": "wikipedia",
            "url": address,
            "facts": [],
            "observed_at": observed,
            "content_sha256": digest,
        }
    )
    doc = sources.Document(
        address,
        f"{title} - Wikipedia",
        "external",
        text,
        fetched_at=observed,
        attributed=True,
        origin="en.wikipedia.org",
        acquisition="registry",
        content_sha256=digest,
    ).screened()
    if not doc.quarantined:
        run["documents"][address] = doc.dump()


def _names(item: dict) -> set[str]:
    return {name_key(value) for value in (item.get("label", ""), *item.get("aliases", ())) if value}


def chosen_items(items: list[dict], company: str | None, qid: str | None = None) -> list[dict]:
    """The Wikidata items that are the company, among those naming its
    website as theirs (P856). A site is shared: microsoft.com is the official
    website of Windows Mail and MSX BASIC as well as of Microsoft, and
    chevron.com of Chevron's subsidiaries in four countries. The item already
    settled on, else those whose label or an alias is the company's name;
    else one item alone, unless its label is the company's name with a
    qualifier, which is how Wikidata names a national subsidiary ("Tyson
    Foods (United Kingdom)"); else all of them, which the crosswalk then
    reports as a conflict rather than guessing."""

    if qid and (settled := [item for item in items if item["qid"] == qid]):
        return settled
    wanted = name_key(company) if company else ""
    if not wanted:
        return items
    named = [item for item in items if wanted in _names(item)]
    if named:
        return named
    if len(items) == 1:
        label = items[0].get("label", "")
        qualified = re.fullmatch(r"(.+?)\s*\([^()]+\)", label)
        if qualified and name_key(qualified[1]) == wanted:
            return []
    return items


def identity_step(
    run: dict, website: str, company: str | None, *, now: float | None = None
) -> bool:
    """Settle a company's identity from Wikidata when its website would not
    be read (refused, disallowed to this crawler by robots.txt, or down).

    The operator supplied the website; Wikidata says which entity names that
    domain as its official website (P856). One such entity, or the one whose
    label is the company's name, is the company. Nothing is read from the
    site itself. One registry operation per call; False once settled, with
    ``run["registry_identity"]["qid"]`` set when an entity was chosen."""

    domain = sources.host(website)
    state = run.setdefault("registry_identity", {"blocked": [], "tasks": [_crosswalk_task(domain)]})
    task = _due(state, time.time() if now is None else now)
    if task is None:
        if until := state.get("waiting_until"):
            run["next_step_at"] = until
            return True
        return False
    packet = _fetch(state, task, run["as_of"], now)
    if task["status"] == "pending":
        return True  # Asked again once its wait is over.
    if task["source"] == "wikidata_search" and packet.get("ids"):
        state["tasks"].append(_wikidata_task(domain, packet["ids"]))
    elif task["source"] == "wikidata":
        items = packet.get("items", [])
        named = chosen_items(items, company)
        chosen = named[0] if len(named) == 1 else None
        if chosen is None:
            state["candidates"] = [item["qid"] for item in items]
        else:
            state["qid"] = chosen["qid"]
            state["label"] = chosen.get("label")
    return True


_RECORD_KEYS = {"source", "url", "observed_at", "content_sha256"}


def _record(run: dict, source: str, target: str, record: dict) -> None:
    """Keep one registry record, replacing an earlier one for ``target``, and
    its facts and statements as a cited reference document."""

    facts = record.get("facts", [])
    text = "\n".join(
        [*(f"{fact['field']}: {fact['value']}" for fact in facts), *record.get("statements", ())]
    )
    observed = now_iso()
    records = run["registry"]["records"]
    records[:] = [row for row in records if row["url"] != target]
    records.append(
        {
            **record,
            "source": source,
            "url": target,
            "observed_at": observed,
            "content_sha256": hashlib.sha256(text.encode()).hexdigest(),
        }
    )
    if text:
        doc = sources.Document(
            target,
            source.replace("_", " ").title(),
            "filing",
            text,
            fetched_at=observed,
            attributed=True,
            origin=sources.host(target),
            acquisition="registry",
            content_sha256=hashlib.sha256(text.encode()).hexdigest(),
        ).screened()
        if not doc.quarantined:
            run["documents"][target] = doc.dump()


def candidates(run: dict) -> list[dict]:
    values = []
    authority = {
        "edgar": 10,
        "edgar_revenue": 10,
        "irs_eo_bmf": 9,
        "irs_990": 10,
        "companies_house": 9,
        "gleif": 8,
        "wikidata": 4,
    }
    for record in run.get("registry", {}).get("records", []):
        if record["url"] not in run["documents"]:
            continue
        for item in record["facts"]:
            field, value = item["field"], item["value"]
            weight = authority[record["source"]]
            if record["source"] == "gleif" and field in {
                "address",
                "city",
                "region",
                "postal_code",
            }:
                if record.get("headquarters_address_basis") == "care_of":
                    continue
                weight = 4
            if record.get("registration_status") == "LAPSED":
                weight -= 2
            values.append(
                {
                    "field": field,
                    "value": value,
                    "method": "registry",
                    "context": None,
                    "evidence": {
                        "url": record["url"],
                        "title": record["source"],
                        "source": "filing",
                        "origin": sources.host(record["url"]),
                        "quote": str(value),
                        "published": item.get("published"),
                        "accessed_at": record["observed_at"],
                        "content_sha256": record["content_sha256"],
                        "registry": record["source"],
                        "authority": weight,
                        "path": item["path"],
                        "basis": item["basis"],
                        "period_end": item.get("period_end"),
                        "currency": item.get("currency"),
                    },
                }
            )
    return values


def report(run: dict) -> dict:
    state = run["registry"]
    return {
        "identifiers": state["identifiers"],
        "identity_conflicts": state["identity_conflicts"],
        "records": state["records"],
        "sources_tried": [
            {key: value for key, value in task.items() if key not in {"expected", "concept"}}
            for task in state["tasks"]
        ],
    }
