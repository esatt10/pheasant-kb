"""A small consultancy's site still yields services, segments, platforms and an industry.

The page below is shaped like a WordPress page builder's output: service names
in ``h4``, their scope in ``span`` elements, a banner of platform logos with no
text at all, and an FAQ naming the industries served. Each assertion is one
thing a thin first-party site states that research had been missing.
"""

from __future__ import annotations

import pytest

pytest.importorskip("pheasant_gtm")

from pheasant_gtm import context, naics, offerings, profiles, sales  # noqa: E402
from pheasant_gtm.evidence import extract  # noqa: E402
from pheasant_gtm.sources import logo_label, parse  # noqa: E402
from pheasant_gtm.technology import logo_technology  # noqa: E402

SITE = "https://pathfinder.example/"

HOME = """<html><head><title>Pathfinder Advisors</title></head><body>
<header><img src="/uploads/pathfinder-logo-800.png" alt="Pathfinder Advisors logo"></header>
<main>
<h1>We build the systems that keep your business moving.</h1>
<section class="banner">
  <div><img src="/uploads/2026/04/MicrosoftDynamics365_Logo_White.png" alt=""></div>
  <div><img src="/uploads/2026/04/boomi-logo.svg" alt=""></div>
  <div><img src="/uploads/2026/04/oracle-logo.svg" alt=""></div>
  <div><img src="/uploads/2026/04/Infios-Logo-300x120.png" alt=""></div>
</section>
<h2 class="title">Our Services:</h2>
<h4 class="title">Supply Chain Advisory</h4>
<div><span>Warehouse process evaluation</span></div>
<div><span>Supply chain performance analysis</span></div>
<h4 class="title">System Selection</h4>
<div><span>ERP system evaluation</span></div>
<h4 class="title">System Implementation &amp; Delivery</h4>
<div><span>ERP implementation</span></div>
<div><span>System integrations</span></div>
<div class="desc">Where the journey begins! Working together to understand your business,
evaluate processes, and perform a gap analysis to determine what you need next.</div>
<a class="button"><span class="button_label">Let's chat!</span></a>
<h3>What industries do you work with?</h3>
<p>We work with supply chain-driven industries where complexity impacts growth, including
manufacturing, food &amp; beverage, pharmaceuticals, chemicals and heavy equipment.</p>
<p>So we built Pathfinder to fix it: we focus on serving mid-market companies.</p>
<p>We help companies build smarter operations, scale with confidence, and we're just
getting started.</p>
</main></body></html>"""


def home():
    doc = parse(SITE, "text/html", HOME, "official")
    doc.attributed = True
    return doc


def test_builder_markup_and_logo_banners_are_read():
    doc = home()
    lines = doc.text.splitlines()
    for line in ("Supply Chain Advisory", "Warehouse process evaluation", "ERP implementation"):
        assert line in lines
    # Calls to action are controls, not content.
    assert "Let's chat!" not in lines
    # The banner has no text; its names are in the file names. The site's own
    # logo sits in the header, which is not content.
    assert doc.logos[:4] == ["Microsoft Dynamics 365", "boomi", "oracle", "Infios"]
    assert not any("Pathfinder" in label for label in doc.logos)
    assert logo_label("dynamics-365-logo.svg") == "dynamics 365"
    assert logo_label("Salesforce logo") == "Salesforce"


def test_a_logo_names_a_technology_only_by_a_whole_spelling():
    assert logo_technology("dynamics 365") == "Microsoft Dynamics 365"
    assert logo_technology("oracle") == "Oracle"
    assert logo_technology("blue arrow") is None
    assert logo_technology("Go") is None
    found = {
        item["value"]: item["evidence"]
        for item in extract(home(), SITE, "Pathfinder Advisors", "2026-12-07")
        if item["field"] == "technology_stack"
    }
    for name in ("Microsoft Dynamics 365", "Boomi", "Oracle", "Infios"):
        assert found[name]["relation"] == "featured_platform"
        assert found[name]["context"] == "featured_logo"


def test_listed_services_and_named_segments_replace_fragments():
    doc = home()
    names = [name for name, _ in offerings.listed_services([doc.title, *doc.text.splitlines()])]
    assert names == [
        "Supply Chain Advisory",
        "System Selection",
        "System Implementation & Delivery",
    ]
    assert sales.audience("chemical companies regain control") == {"Chemicals"}
    assert sales.audience("align people") == set()
    assert sales.audience("companies bring structure") == set()
    assert sales.audience("business and residential package shippers") == {
        "business and residential package shippers"
    }
    page = {"url": SITE, "text": f"{doc.title}\n{doc.text}"}
    report = {
        "website": SITE,
        "configured_domain": "pathfinder.example",
        "company": "Pathfinder Advisors",
        "as_of": "2026-12-07",
        "source_outcomes": [
            {
                "url": SITE,
                "kind": "official",
                "attributed": True,
                "quarantined": False,
                "published": None,
                "accessed_at": "2026-12-07T00:00:00+00:00",
            }
        ],
    }
    buyers, _, _ = sales.archived(report, {"page": page})
    assert set(buyers) == {
        "Manufacturing",
        "Food & beverage",
        "Pharmaceuticals & life sciences",
        "Chemicals",
        "Heavy equipment & machinery",
        "Mid-market companies",
    }


def test_industry_is_inferred_with_a_stated_confidence_and_basis():
    doc = home()
    inferred = naics.infer([(line, doc.url) for line in doc.text.splitlines()])
    assert inferred["source"] == "inferred" and inferred["method"] == "activity_rules"
    assert inferred["sector_code"] == "54"
    assert inferred["industry"] == "Professional, Scientific, and Technical Services"
    assert inferred["confidence"]["sector"] >= inferred["confidence"]["industry"] > 0
    assert inferred["confidence_label"] in {"high", "medium", "low"}
    assert {row["code"] for row in inferred["basis"]} >= {"541512", "541614"}
    assert all(row["evidence_urls"] == [SITE] for row in inferred["basis"])
    # No activity wording at all is not a guess.
    assert naics.infer([("Contact us", SITE)]) is None
    # Every rule names a real code.
    assert naics._compiled_rules()


def test_descriptions_are_third_person_and_functional():
    proof = {
        "quote": "We help companies build smarter operations, scale with confidence, "
        "and we're just getting started."
    }
    assert profiles.lead(proof, "Pathfinder Advisors") == (
        "Pathfinder Advisors helps companies build smarter operations, scale with confidence."
    )
    fields = {
        "products_services": {"status": "observed", "value": ["System Selection", "ERP Advisory"]},
        "customer_segments": {
            "status": "observed",
            "value": ["Chemicals", "Manufacturing", "Mid-market companies"],
        },
    }
    assert context.profile_statement("Pathfinder Advisors", fields, ["Boomi", "Oracle"]) == (
        "Pathfinder Advisors offers ERP advisory and system selection. It names chemicals and "
        "manufacturing among the customers it serves, with a focus on mid-market companies. "
        "Its website features Boomi and Oracle."
    )
    assert context.profile_statement("Pathfinder Advisors", {}, []) is None
