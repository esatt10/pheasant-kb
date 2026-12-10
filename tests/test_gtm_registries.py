"""Registry crosswalk and field resolution through the GTM workflow."""

from __future__ import annotations

import json
import time
from urllib.parse import urlsplit

import pytest

pytest.importorskip("pheasant_gtm")

from pheasant_gtm import registries, sources, worker, workflow  # noqa: E402
from pheasant_gtm.catalog import Request, ordered_fields  # noqa: E402

from pheasant.assistant.decisions import Choice, DecisionResult  # noqa: E402

SITE = "https://example-power.test/"
NAME = "Example Power"
CIK = "0000000042"
LEI = "AAAAAAAAAAAAAAAAAA00"
EIN = "123456789"
CH = "SC123456"


def entity(site, **identifiers):
    claims = {"P856": site, **identifiers}
    return {
        "claims": {
            key: [{"rank": "normal", "mainsnak": {"datavalue": {"value": value}}}]
            for key, value in claims.items()
        },
        "descriptions": {"en": {"value": "Electricity system operator"}},
    }


def crosswalk(*items):
    return {
        "results": {
            "bindings": [
                {"item": {"value": "http://www.wikidata.org/entity/" + item}} for item in items
            ]
        }
    }


@pytest.fixture
def run_registry(monkeypatch):
    def sandbox(operation, **payload):
        return worker._dispatch({"operation": operation, **payload})

    monkeypatch.setattr(workflow, "parse_in_sandbox", sandbox)
    monkeypatch.setattr(registries, "parse_in_sandbox", sandbox)

    def run(network, *, registry_ids=None, markup=""):
        def read(address, _robots):
            assert address == SITE
            return (
                SITE,
                "text/html",
                f"<title>{NAME}</title>{markup}<p>{NAME} operates an electricity market.</p>",
            )

        monkeypatch.setattr(sources, "_request", network)
        target = Request(
            company=NAME,
            website=SITE,
            search=False,
            acquisition={
                "registries": True,
                "follow_links": False,
                "registry_ids": registry_ids or {},
            },
        )
        state = workflow.initialize(target)
        state["as_of"] = "2026-12-06"
        clock = time.time()
        for _ in range(20):
            # The connector sleeps until next_step_at; the test moves its clock.
            clock = max(clock, state.get("next_step_at") or clock)
            workflow.advance(state, reader=read, renderer=None, env={}, now=clock)
            state = json.loads(json.dumps(state))
            if state["phase"] == "complete":
                return workflow.profile(state)
        pytest.fail("registry run did not finish")

    return run


def test_verified_ids_reconcile_registries_and_cite_the_selected_fiscal_period(
    run_registry, monkeypatch, tmp_path
):
    bmf = tmp_path / "eo.csv"
    bmf.write_text(f"EIN,NAME,SUBSECTION,NTEE_CD,STATUS\n{EIN},Example Power nonprofit,04,W80,01\n")
    monkeypatch.setenv("PHEASANT_GTM_IRS_EO_BMF", str(bmf))
    monkeypatch.setenv("PHEASANT_GTM_COMPANIES_HOUSE_API_KEY", "fixture-key")
    monkeypatch.setenv("PHEASANT_GTM_SEC_USER_AGENT", "Fixture team operations@example.test")
    hosts = []

    def network(address, _deadline, headers):
        parts = urlsplit(address)
        hosts.append(parts.hostname)
        if parts.hostname == "query.wikidata.org":
            packet = crosswalk("Q42", "Q43", "Q44")
        elif parts.hostname == "www.wikidata.org":
            assert headers["User-Agent"].startswith("PheasantResearch/1.0 (")
            packet = {
                "entities": {
                    "Q42": entity(SITE, P5531=CIK, P1278=LEI),
                    "Q43": entity(SITE, P1278=LEI, P1297=EIN, P2622=CH),
                    "Q44": entity("https://other.example/", P5531="9999"),
                }
            }
        elif parts.hostname == "data.sec.gov":
            assert headers["User-Agent"] == "Fixture team operations@example.test"
            if parts.path.startswith("/submissions/"):
                packet = {
                    "cik": 42,
                    "name": "Example Grid Corporation",
                    "addresses": {"business": {"city": "Carmel", "stateOrCountry": "IN"}},
                    "sicDescription": "Electric Services",
                    "exchanges": ["NASDAQ"],
                    "tickers": ["EXGP"],
                }
            else:
                packet = {
                    "cik": 42,
                    "units": {
                        "USD": [
                            {
                                "start": "2025-07-01",
                                "end": "2026-06-30",
                                "filed": "2026-08-15",
                                "val": 100,
                                "form": "10-K",
                                "fp": "FY",
                                "fy": 2025,
                            },
                            {
                                "start": "2026-04-01",
                                "end": "2026-06-30",
                                "filed": "2026-08-15",
                                "val": 25,
                                "form": "10-K",
                            },
                            {
                                "start": "2026-07-01",
                                "end": "2027-06-30",
                                "filed": "2027-09-01",
                                "val": 200,
                                "form": "10-K",
                            },
                        ]
                    },
                }
        elif parts.hostname == "api.gleif.org":
            packet = {
                "data": {
                    "attributes": {
                        "lei": LEI,
                        "entity": {
                            "legalName": {"name": "Example Grid Corporation"},
                            "headquartersAddress": {"city": "Wilmington"},
                            "otherNames": [
                                {"type": "PREVIOUS_LEGAL_NAME", "name": "Former Grid Company"}
                            ],
                        },
                        "registration": {"status": "LAPSED"},
                    }
                }
            }
        elif parts.hostname == "api.company-information.service.gov.uk":
            assert headers["Authorization"].startswith("Basic ")
            packet = {
                "company_number": CH,
                "company_name": "Example Grid Corporation",
                "company_status": "active",
            }
        else:
            pytest.fail(f"unexpected registry origin {parts.hostname}")
        return 200, {"content-type": "application/json"}, json.dumps(packet).encode()

    result = run_registry(network)
    report, fields = result["registry"], result["fields"]
    assert report["identifiers"] == {"cik": CIK, "lei": LEI, "ein": EIN, "companies_house": CH}
    assert report["identity_conflicts"] == []
    assert fields["name"]["value"] == NAME
    assert fields["legal_name"]["value"] == "Example Grid Corporation"
    assert fields["city"]["value"] == "Carmel"
    assert fields["city"]["alternatives"][0]["value"] == "Wilmington"
    assert fields["annual_revenue"]["value"] == 100
    assert fields["revenue_fiscal_year"]["value"] == 2025
    assert fields["revenue_fiscal_year"]["evidence"][0]["path"] == "/units/USD/0/fy"
    proof = fields["annual_revenue"]["evidence"][0]
    assert (proof["basis"], proof["currency"], proof["period_end"], proof["path"]) == (
        "disclosed",
        "USD",
        "2026-06-30",
        "/units/USD/0/val",
    )
    assert fields["tax_status"]["value"] == "501(c)(4)"
    assert fields["ntee_code"]["value"] == "W80"
    assert any(
        row.get("registration_status") == "LAPSED" and row["former_names"]
        for row in report["records"]
    )
    assert hosts.count("data.sec.gov") == 2
    assert result["crawl_coverage"]["collection_budget_used"] == 0


LEGAL_NAME_MARKUP = (
    '<script type="application/ld+json">'
    + json.dumps(
        {"@type": "Organization", "name": NAME, "legalName": "Example Power plc", "url": SITE}
    )
    + "</script>"
)


def test_a_registry_that_could_not_be_read_leaves_the_sites_legal_name(run_registry):
    hosts = []

    def network(address, _deadline, headers):
        host = urlsplit(address).hostname
        hosts.append(host)
        if host == "query.wikidata.org":
            return 200, {}, json.dumps(crosswalk("Q42")).encode()
        assert headers["User-Agent"].startswith("PheasantResearch/1.0 (")
        return 429, {}, b"Too many requests"

    result = run_registry(network, markup=LEGAL_NAME_MARKUP)
    assert [task["status"] for task in result["registry"]["sources_tried"]] == [
        "read",
        "unavailable",
    ]
    assert result["fields"]["legal_name"]["value"] == "Example Power plc"


def test_ambiguous_wikidata_entities_do_not_send_conflicting_identifiers(run_registry):
    def network(address, _deadline, _headers):
        host = urlsplit(address).hostname
        if host == "query.wikidata.org":
            packet = crosswalk("Q42", "Q43")
        elif host == "www.wikidata.org":
            packet = {
                "entities": {
                    "Q42": entity(SITE, P5531=CIK),
                    "Q43": entity(SITE, P1297=EIN),
                }
            }
        else:
            pytest.fail(f"an uncorroborated identifier reached {host}")
        return 200, {}, json.dumps(packet).encode()

    result = run_registry(network, markup=LEGAL_NAME_MARKUP)
    assert result["registry"]["identity_conflicts"] == [{"wikidata_items": ["Q42", "Q43"]}]
    assert not result["registry"]["identifiers"]
    assert result["fields"]["legal_name"]["status"] == "missing"


def test_care_of_lei_address_remains_registry_evidence_without_becoming_headquarters():
    run = workflow.initialize(Request(website=SITE))
    run["registry"] = {"records": []}
    target = f"https://api.gleif.org/api/v1/lei-records/{LEI}"
    packet = {
        "data": {
            "attributes": {
                "lei": LEI,
                "entity": {
                    "legalName": {"name": "Example Power, Inc."},
                    "headquartersAddress": {
                        "addressLines": ["C/O Registered Agent", "Example Street"],
                        "city": "Wilmington",
                        "region": "US-DE",
                        "postalCode": "19801",
                    },
                },
                "registration": {"status": "LAPSED"},
            }
        },
    }
    record = registries.parse(json.dumps(packet), "gleif", LEI, "2026-12-06")
    registries._record(run, "gleif", target, record)
    assert record["headquarters_address_basis"] == "care_of"
    assert any(fact["value"] == "Wilmington" for fact in record["facts"])
    assert {item["field"] for item in registries.candidates(run)} == {"legal_name"}


def test_irs_master_file_supplies_address_and_dated_return_revenue(tmp_path):
    snapshot = tmp_path / "eo.csv"
    snapshot.write_text(
        "EIN,NAME,SUBSECTION,STREET,CITY,STATE,ZIP,TAX_PERIOD,REVENUE_AMT\n"
        f"{EIN},Example Power,04,One Main Street,Portland,OR,97035,202412,8000000\n",
        encoding="utf-8",
    )
    current = registries._irs_file(snapshot, EIN, "2026-12-06")
    facts = {fact["field"]: fact for fact in current["facts"]}
    assert facts["city"]["value"] == "Portland"
    assert facts["tax_status"]["value"] == "501(c)(4)"
    assert facts["annual_revenue"]["value"] == 8_000_000
    assert facts["annual_revenue"]["path"] == "REVENUE_AMT"
    assert facts["annual_revenue"]["period_end"] == "2024-12-31"
    assert facts["revenue_fiscal_year"]["value"] == 2024
    run = workflow.initialize(Request(website=SITE))
    run["registry"] = {"records": []}
    target = "https://irs.example/eo.csv"
    registries._record(run, "irs_eo_bmf", target, current)
    report = workflow.resolve(
        ordered_fields(Request(website=SITE)), registries.candidates(run), "2026-12-06"
    )
    assert report["annual_revenue"]["value"] == 8_000_000
    assert report["annual_revenue"]["evidence"][0]["published"] is None
    assert report["annual_revenue"]["evidence"][0]["period_end"] == "2024-12-31"
    earlier = registries._irs_file(snapshot, EIN, "2024-12-01")
    assert not any(fact["field"] == "annual_revenue" for fact in earlier["facts"])


def test_irs_990_requires_the_same_ein_and_a_complete_fiscal_year():
    xml = f"""
    <Return xmlns="http://www.irs.gov/efile">
      <ReturnHeader>
        <ReturnTypeCd>990</ReturnTypeCd>
        <ReturnTs>2026-05-01T10:00:00Z</ReturnTs>
        <TaxPeriodBeginDt>2025-01-01</TaxPeriodBeginDt>
        <TaxPeriodEndDt>2025-12-31</TaxPeriodEndDt>
        <TaxYr>2025</TaxYr>
        <Filer><EIN>{EIN}</EIN></Filer>
      </ReturnHeader>
      <ReturnData><IRS990><CYTotalRevenueAmt>612345</CYTotalRevenueAmt></IRS990></ReturnData>
    </Return>"""
    parsed = registries.parse(xml, "irs_990", EIN, "2026-12-06")
    assert {row["field"]: row["value"] for row in parsed["facts"]} == {
        "annual_revenue": 612345,
        "revenue_currency": "USD",
        "revenue_fiscal_year": 2025,
    }
    assert not registries.parse(
        xml.replace("2025-01-01", "2025-07-01"), "irs_990", EIN, "2026-12-06"
    )["facts"]
    with pytest.raises(ValueError, match="EIN"):
        registries.parse(xml, "irs_990", "111111111", "2026-12-06")


def test_naics_uses_the_selected_decider_for_a_proposal_and_can_abstain():
    request = Request(website=SITE, review=True, decisions=True, acquisition={"registries": True})
    run = workflow.initialize(request)
    run["candidates"] = [
        {
            "field": "industry",
            "value": "Electric Power Generation, Transmission and Distribution",
            "method": "registry",
            "context": None,
            "evidence": {
                "url": SITE,
                "source": "filing",
                "origin": "example-power.test",
                "published": None,
                "quote": "Electric Power Generation, Transmission and Distribution",
            },
        }
    ]

    class Model:
        mode = "apply"

        def __init__(self, probability):
            self.probability = probability

        def decide(self, evidence, questions):
            assert "Transmission" in evidence
            options = {item["value"] for item in questions[0]["choices"]}
            assert {"2211", "insufficient"} <= options
            return DecisionResult(
                {
                    "naics": Choice(
                        "naics",
                        "2211",
                        {
                            "2211": self.probability,
                            "insufficient": 1 - self.probability,
                        },
                        None,
                    ),
                },
                seconds=0,
            )

    workflow._review_naics(run, ordered_fields(request), Model(0.96))
    assert run["naics_review"]["status"] == "proposed"
    assert run["naics_review"]["code"] == "2211"
    # A confident proposal is the company's classification, marked as inferred
    # by a decision and carrying the probability it was proposed with.
    proposed = workflow.profile(run)["classification"]
    assert proposed["code"] == "2211" and proposed["source"] == "proposed"
    assert proposed["method"] == "decision"
    assert proposed["confidence"]["sector"] == 0.96
    run.pop("naics_review")
    workflow._review_naics(run, ordered_fields(request), Model(0.55))
    assert run["naics_review"]["status"] == "abstained"


def test_a_foreign_edgar_address_does_not_supply_a_country_code_as_its_region():
    packet = {
        "cik": 1467373,
        "name": "Accenture plc",
        "addresses": {
            "business": {
                "street1": "1 GRAND CANAL SQUARE",
                "city": "DUBLIN",
                "stateOrCountry": "L2",
                "zipCode": "D2",
                "isForeignLocation": None,
            }
        },
        "exchanges": ["NYSE"],
        "tickers": ["ACN"],
    }
    facts = {
        fact["field"]: fact["value"] for fact in registries._edgar(packet, "0001467373")["facts"]
    }
    assert "region" not in facts and "postal_code" not in facts
    assert facts["city"] == "DUBLIN" and facts["ticker"] == "ACN"

    packet["addresses"]["business"].update(stateOrCountry="IN", zipCode="46032", city="CARMEL")
    facts = {
        fact["field"]: fact["value"] for fact in registries._edgar(packet, "0001467373")["facts"]
    }
    assert facts["region"] == "IN" and facts["postal_code"] == "46032"


def test_a_region_switch_turns_registries_on_for_targets_that_do_not_say(monkeypatch):
    from pheasant_gtm import connector

    unset = {"target": {"company": NAME, "website": SITE}}
    declined = {"target": {**unset["target"], "acquisition": {"registries": False}}}
    assert not connector.effective_target(None, unset, []).acquisition.registries
    monkeypatch.setenv(connector.REGISTRIES_ENV, "on")
    assert connector.effective_target(None, unset, []).acquisition.registries
    assert not connector.effective_target(None, declined, []).acquisition.registries
