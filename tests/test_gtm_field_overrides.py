"""Estimates, a company's own identity facts, and an operator's manual values.

A round figure a company states ("approximately 814,000 people") is published
as an estimate, labelled so, until an exact figure or a manual value replaces
it. Short identity facts from the company's own site are published when they
have the shape of what they name. A manual value stands until it is cleared,
with what research found beside it, and is republished without collecting
anything again.
"""
# ruff: noqa: E402

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

pytest.importorskip("pheasant_gtm")

from fastapi.testclient import TestClient
from pheasant_gtm import connector as gtm_connector
from pheasant_gtm import evidence, sources
from pheasant_gtm.catalog import DEFAULT_FIELDS

from pheasant.api.app import create_app
from pheasant.mcp_server.tools import PheasantTools
from pheasant.registry.source_registry import SourceRegistry

SITE = "https://acme.example/"
SOURCE = "acme-catalog"
PREFIX = f"/gtm/catalogs/{SOURCE}"
LINKEDIN = "https://www.linkedin.com/company/acme-analytics"
PAGE = (
    "<title>Acme</title>"
    '<script type="application/ld+json">'
    + json.dumps(
        {
            "@type": "Organization",
            "name": "Acme",
            "legalName": "Acme Analytics Inc.",
            "url": SITE,
            "sameAs": [LINKEDIN],
            "address": {
                "@type": "PostalAddress",
                "streetAddress": "100 Main Street",
                "addressLocality": "Lafayette",
                "addressRegion": "IN",
                "postalCode": "47901",
            },
        }
    )
    + "</script>"
    "<p>Acme provides analytics for warehouse operations.</p>"
    "<p>Acme employs approximately 1,200 people across nine countries.</p>"
    "<p>Acme generated revenues of approximately $74 million in fiscal year 2025.</p>"
)


def _doc(text: str, published: str | None = None) -> sources.Document:
    return sources.Document(
        SITE + "about", "About Acme", "official", text, attributed=True, published=published
    )


def _extract(text: str, published: str | None = None) -> list[dict]:
    today = datetime.now(UTC).date().isoformat()
    return evidence.extract(_doc(text, published), SITE, "Acme", today)


def test_profile_links_that_differ_only_in_spelling_are_one_profile():
    today = datetime.now(UTC).date().isoformat()
    found = []
    for link in (
        "https://linkedin.com/company/Acme-Analytics/",
        LINKEDIN,
        "https://www.linkedin.com/company/acme-analytics/jobs/",
        "https://facebook.com/AcmeAnalytics/",
    ):
        doc = sources.Document(
            SITE,
            "Acme",
            "official",
            "Acme provides analytics.",
            attributed=True,
            links=[(link, "")],
        )
        found.extend(evidence.extract(doc, SITE, "Acme", today))
    values = {
        (item["field"], item["value"])
        for item in found
        if item["field"] in {"linkedin_company", "linkedin_handle", "facebook_company"}
    }
    assert values == {
        ("linkedin_company", LINKEDIN),
        ("linkedin_handle", "company/acme-analytics"),
        ("facebook_company", "https://www.facebook.com/AcmeAnalytics"),
    }


def test_a_stated_round_figure_is_an_estimate_and_an_exact_one_replaces_it():
    today = datetime.now(UTC).date().isoformat()
    approximate = _extract(
        "Our approximately 814,000 people serve clients. We serve more than 9,000 clients "
        "and generated revenues of approximately $74 billion in fiscal year 2025."
    )
    found = {(item["field"], item["method"]): item for item in approximate}
    assert found["employees", "estimate"]["value"] == 814_000
    assert found["employees", "estimate"]["estimate"] == {
        "qualifier": "approximately",
        "stated": "approximately 814,000 people",
    }
    assert found["annual_revenue", "estimate"]["value"] == 74 * 10**9
    assert found["revenue_currency", "estimate"]["value"] == "USD"
    assert found["revenue_fiscal_year", "estimate"]["value"] == 2025
    # Clients are not people the company employs, and a forecast is not revenue.
    assert not _extract("We serve more than 9,000 people every day.")
    assert not [
        item
        for item in _extract("We expect revenues of approximately $80 billion in fiscal year 2027.")
        if item["field"] == "annual_revenue"
    ]

    resolved = evidence.resolve(list(DEFAULT_FIELDS), approximate, today)
    assert resolved["employees"]["status"] == "estimated"
    assert resolved["employees"]["estimate"]["stated"] == "approximately 814,000 people"
    assert resolved["employee_range"]["status"] == "estimated"
    assert resolved["employee_range"]["value"] == "10,001+"
    assert resolved["annual_revenue"]["status"] == "estimated"
    # The CRM preview never takes an approximate figure as exact.
    preview = evidence.crm_preview(list(DEFAULT_FIELDS), resolved)
    assert "numberofemployees" not in json.dumps(preview)

    exact = _extract("We have 813,452 employees.", published=today)
    resolved = evidence.resolve(list(DEFAULT_FIELDS), approximate + exact, today)
    assert resolved["employees"]["status"] == "observed"
    assert resolved["employees"]["value"] == 813_452
    assert "estimate" not in resolved["employees"]
    assert resolved["employee_range"]["status"] == "derived"


def test_estimates_identity_facts_and_manual_values_on_both_surfaces(monkeypatch, loaded_config):
    monkeypatch.setattr(loaded_config.sync.scheduler, "enabled", False)
    monkeypatch.setattr(loaded_config.sync.scheduler, "startup_sync", False)
    fetches = []

    def fetch(target, _robots, **_options):
        fetches.append(target)
        return target, "text/html", PAGE

    monkeypatch.setattr(gtm_connector, "fetch", fetch)
    from pheasant_gtm import runtime, worker

    monkeypatch.setattr(
        runtime,
        "_parse",
        lambda operation, payload: worker._dispatch({"operation": operation, **payload}),
    )
    tools = PheasantTools(loaded_config)
    with TestClient(create_app(loaded_config), base_url="http://localhost:8765") as client:
        reply = client.post(
            "/gtm/collections",
            json={
                "name": SOURCE,
                "company_id": "acme",
                "sync_now": False,
                "target": {
                    "company": "Acme",
                    "website": SITE,
                    "urls": [],
                    "search": False,
                    "acquisition": {"follow_links": False, "max_attempts": 1},
                },
            },
        )
        assert reply.status_code == 200, reply.text
        SourceRegistry(loaded_config, tools.state).adopt(SOURCE)
        tools.engine.sync_source(SOURCE, "incremental")
        acme = client.get(PREFIX + "/companies/acme").json()
        fields = acme["fields"]

        # The company's own identity facts are published, not withheld.
        assert fields["legal_name"]["value"] == "Acme Analytics Inc."
        assert fields["city"]["value"] == "Lafayette"
        assert fields["postal_code"]["value"] == "47901"
        assert fields["linkedin_company"]["value"] == LINKEDIN
        assert fields["linkedin_handle"]["value"] == "company/acme-analytics"
        assert not fields["legal_name"]["withheld"]
        assert "Legal name (observed): Acme Analytics Inc." in acme["markdown"]

        # Approximate figures are estimates, and say so wherever they appear.
        employees = fields["employees"]
        assert (employees["status"], employees["value"]) == ("estimated", 1200)
        assert employees["estimate"]["stated"] == "approximately 1,200 people"
        assert fields["employee_range"]["status"] == "estimated"
        assert fields["annual_revenue"]["value"] == 74_000_000
        assert fields["annual_revenue"]["status"] == "estimated"
        assert (
            "Employees (estimate; the company states approximately 1,200 people): 1200"
            in acme["markdown"]
        )
        hubspot = {row["field"]: row for row in acme["hubspot"]}
        assert hubspot["employees"]["estimate"] and hubspot["employees"]["status"] == "review"
        found = client.post(PREFIX + "/query", json={"field": "employees", "status": "estimated"})
        assert [row["company_id"] for row in found.json()["companies"]] == ["acme"]

        # A manual value is refused where research owns the answer, and when
        # it is not the field's type.
        refused = client.put(PREFIX + "/companies/acme/fields/naics_code", json={"value": "541512"})
        assert refused.status_code in {400, 422} and "cannot be set manually" in refused.text
        refused = client.put(PREFIX + "/companies/acme/fields/employees", json={"value": "many"})
        assert refused.status_code in {400, 422}
        assert client.put(
            PREFIX + "/companies/acme/fields/nope", json={"value": 1}
        ).status_code in {
            400,
            422,
        }

        reply = client.put(
            PREFIX + "/companies/acme/fields/employees",
            json={"value": 900, "note": "Confirmed with the account team"},
        )
        assert reply.status_code == 200, reply.text
        assert reply.json()["overrides"]["employees"]["value"] == 900
        assert client.get(PREFIX + "/companies/acme").json()["publication_pending"]
        before = len(fetches)
        tools.engine.sync_source(SOURCE, "incremental")
        assert len(fetches) == before  # republished from the saved pages
        manual = client.get(PREFIX + "/companies/acme").json()
        employees = manual["fields"]["employees"]
        assert (employees["status"], employees["value"]) == ("manual", 900)
        assert employees["manual"]["note"] == "Confirmed with the account team"
        assert employees["research"]["status"] == "estimated"
        assert employees["research"]["value"] == 1200
        assert manual["fields"]["employee_range"]["value"] == "501–1,000"
        assert "Employees (set manually): 900" in manual["markdown"]
        assert not manual["publication_pending"]

        # MCP takes the same values through sync_gtm_company.
        set_by_agent = tools_call(
            client,
            loaded_config,
            "sync_gtm_company",
            {"company_id": "acme", "overrides": {"city": {"value": "Indianapolis"}}},
        )
        assert set_by_agent["overrides"]["city"]["value"] == "Indianapolis"
        assert set(set_by_agent["overrides"]) == {"employees", "city"}

        # A new research pass keeps every manual value.
        tools.engine.sync_source(SOURCE, "full")
        assert len(fetches) > before
        current = client.get(PREFIX + "/companies/acme").json()["fields"]
        assert current["employees"]["value"] == 900 and current["city"]["value"] == "Indianapolis"

        # Cleared, the researched estimate is published again.
        assert client.delete(PREFIX + "/companies/acme/fields/employees").status_code == 200
        assert client.delete(PREFIX + "/companies/acme/fields/city").status_code == 200
        tools.engine.sync_source(SOURCE, "incremental")
        cleared = client.get(PREFIX + "/companies/acme").json()["fields"]
        assert (cleared["employees"]["status"], cleared["employees"]["value"]) == (
            "estimated",
            1200,
        )
        assert cleared["city"]["value"] == "Lafayette"


def tools_call(client: TestClient, config, name: str, arguments: dict) -> dict:
    headers = {"accept": "application/json, text/event-stream"}
    hello = client.post(
        "/mcp/",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "gtm-override-test", "version": "1"},
            },
        },
    )
    assert hello.status_code == 200, hello.text
    reply = client.post(
        "/mcp/",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": name,
                "arguments": {
                    "knowledge_base": config.knowledge_base_id,
                    "source_name": SOURCE,
                    **arguments,
                },
            },
        },
    )
    assert reply.status_code == 200, reply.text
    result = reply.json()["result"]
    assert not result.get("isError"), result
    return (
        result["structuredContent"]
        if "structuredContent" in result
        else json.loads(result["content"][0]["text"])
    )
