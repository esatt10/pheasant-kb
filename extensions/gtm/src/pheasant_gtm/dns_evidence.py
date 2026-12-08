"""Passive public DNS observations for the verified company domain."""

from __future__ import annotations

import hashlib
import json
import time
from urllib.parse import urlencode

from pheasant_gtm import sources
from pheasant_gtm.evidence import candidate

_TXT = (
    ("include:spf.protection.outlook.com", "Microsoft 365", "email DNS", "dns_routing"),
    ("include:_spf.google.com", "Google Workspace", "email DNS", "dns_routing"),
    (
        "atlassian-domain-verification=",
        "Atlassian Cloud",
        "domain verification",
        "dns_verification",
    ),
    (
        "google-site-verification=",
        "Google Site Verification",
        "domain verification",
        "dns_verification",
    ),
)
_CNAME = (("okta.com", "Okta"), ("okta-emea.com", "Okta"), ("auth0.com", "Auth0"))


def discover(domain: str, record: str) -> tuple[str, list[dict]]:
    address = "https://dns.google/resolve?" + urlencode({"name": domain, "type": record})
    status, _, body = sources._request(
        address, time.monotonic() + 8, {"Accept": "application/dns-json"}
    )
    if status != 200:
        raise sources.FetchError(f"DNS resolver HTTP {status}", status=status)
    packet = json.loads(body)
    if packet.get("Status") not in {0, 3}:
        raise sources.FetchError("DNS resolver returned no usable answer")
    output = []
    for row in packet.get("Answer", [])[:50]:
        if str(row.get("name", "")).casefold().rstrip(".") != domain:
            continue
        value = row.get("data")
        if not isinstance(value, str):
            continue
        if record == "TXT" and row.get("type") == 16:
            content = value.strip('"').casefold()
            for token, name, category, relation in _TXT:
                matched = (
                    content.startswith(token)
                    if relation == "dns_verification"
                    else (content.startswith("v=spf1 ") and token in content.split())
                )
                if matched:
                    output.append(
                        {"name": name, "category": category, "relation": relation, "quote": token}
                    )
        elif record == "CNAME" and row.get("type") == 5:
            content = value.casefold().rstrip(".")
            for suffix, name in _CNAME:
                if content == suffix or content.endswith("." + suffix):
                    output.append(
                        {
                            "name": name,
                            "category": "Security and identity",
                            "relation": "dns_routing",
                            "quote": content,
                        }
                    )
    return address, output


def step(run: dict) -> bool:
    base = sources.host(run["website"])
    state = run.setdefault("dns_evidence", {"attempted": [], "candidates": []})
    if state.get("blocked") or len(state["attempted"]) >= 2:
        return False
    kind, domain = ("TXT", base) if not state["attempted"] else ("CNAME", f"sso.{base}")
    row = {"kind": kind, "domain": domain}
    state["attempted"].append(row)
    try:
        address, found = discover(domain, kind)
    except (sources.FetchError, ValueError, TypeError, AttributeError, RecursionError) as error:
        row["status"] = "unavailable"
        state["blocked"] = getattr(error, "status", None) == 429
        return True
    row.update(url=address, status="observed" if found else "no_matching_records")
    if not found:
        return True
    text = "\n".join(f"{item['name']}: {item['quote']}" for item in found)
    digest = hashlib.sha256(text.encode()).hexdigest()
    doc = sources.Document(
        address,
        f"{kind} records for {domain}",
        "external",
        text,
        attributed=True,
        origin=base,
        acquisition="dns",
        content_sha256=digest,
    )
    run["documents"][address] = doc.dump()
    for item in found:
        observation = candidate(
            "technology_stack",
            item["name"],
            doc,
            item["quote"],
            "structured",
            item["relation"],
        )
        observation["evidence"].update(
            relation=item["relation"],
            category=item["category"],
            channel="dns",
            basis="observed_dns_record",
        )
        state["candidates"].append(observation)
    return True
