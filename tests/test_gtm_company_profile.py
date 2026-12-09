"""A small consultancy's site still yields services, segments, platforms and an industry.

The page below is shaped like a WordPress page builder's output: service names
in ``h4``, their scope in ``span`` elements, a banner of platform logos with no
text at all, and an FAQ naming the industries served. Each assertion is one
thing a thin first-party site states that research had been missing.
"""

from __future__ import annotations

import pytest

pytest.importorskip("pheasant_gtm")

from pheasant_gtm import context, naics, offerings, profiles, sales, workflow  # noqa: E402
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


CAREERS = """<html><head><title>Hiring</title></head><body><main>
<h2>WHAT WE DO</h2>
<p>Create one source of truth</p><p>Connect systems so they actually work together</p>
<p>Build processes for real operations</p>
<h2>WHERE WE WORK</h2>
<p>Manufacturing</p><p>Food and Beverage</p><p>Heavy Equipment</p>
<h3>The Pathfinder Methodology</h3>
</main></body></html>"""

CAPABILITIES = """<html><head><title>What We Do | Northwind</title></head><body><main>
<h1>What we do</h1>
<p>Reinvent what your business could be</p>
<p>Our wide range of capabilities, ecosystem partnerships and industry expertise can help your
business become the next best version of itself.</p>
<h2>Capabilities</h2>
<h3>Artificial Intelligence and Data</h3><p>Use AI with purpose</p>
<p>AI is more accessible than ever, and it is rapidly transforming enterprises and the ways we
live and work.</p>
<h3>Cloud</h3><p>Take the world by cloud</p>
<p>Every day, cloud computing becomes more integral in driving reinvention and meeting the needs
of people around the world.</p>
<h3>Managed Services</h3><p>Change more, faster</p>
<p>As organizations strive to optimize cost and accelerate growth, managed services can help to
prepare them to reinvent operations.</p>
<h2>Industries</h2>
<p>Unmatched industry expertise</p>
<h3>Aerospace and Defense</h3><p>Navigate headwinds</p>
<p>From economic uncertainty and supply chain disruptions to skill gaps, the industry is being
challenged on every side at once.</p>
<h3>Automotive</h3><p>Shift into reinvention</p>
</main></body></html>"""


def test_a_service_list_ends_where_the_page_moves_on():
    # A careers page's "what we do" is a pitch to candidates, and the industries
    # beneath it are markets: neither is an offering.
    careers = parse("https://pathfinder.example/hiring/", "text/html", CAREERS, "official")
    careers.attributed = True
    lines = offerings._phrases(careers)
    assert [name for name, _ in offerings.listed_services(lines)] == [
        "Create one source of truth",
        "Connect systems so they actually work together",
        "Build processes for real operations",
    ]
    assert list(offerings._candidate_names(careers, "Pathfinder Advisors", lines)) == []
    assert sales.segment_name("Food and Beverage") and not sales.segment_name("System Selection")
    # The builder page's methodology steps follow a sentence that ends the list.
    doc = home()
    lines = [doc.title, *doc.text.splitlines()]
    assert "Trailhead" not in [name for name, _ in offerings.listed_services(lines)]


def test_a_large_site_lists_capabilities_and_industries_as_cards():
    doc = parse("https://northwind.example/services", "text/html", CAPABILITIES, "official")
    doc.attributed = True
    names = [name for name, _ in offerings.listed_services(offerings._phrases(doc))]
    assert names == ["Artificial Intelligence and Data", "Cloud", "Managed Services"]
    every = doc.text.splitlines()
    heading = every.index("Industries")
    assert sales._listed_industries(every[heading + 1 :]) == {"Aerospace & defense", "Automotive"}


def test_a_clause_is_not_an_audience_and_every_coordinated_verb_agrees():
    assert sales.audience("clients reinvent their businesses") == set()
    assert profiles.lead(
        {
            "quote": "We help align people, processes, technology, and data, then provide "
            "practical recommendations and implement solutions that reduce bottlenecks."
        },
        "Pathfinder Advisors",
    ) == (
        "Pathfinder Advisors helps align people, processes, technology, and data, then provides "
        "practical recommendations and implements solutions that reduce bottlenecks."
    )


@pytest.mark.parametrize("sector", [0.36, 0.54, 0.55])
def test_a_low_confidence_industry_guess_is_published_as_a_low_confidence_sector(
    monkeypatch, sector
):
    # Prod, 2026-12-08: a pharma company and a SaaS company published as
    # colleges and a bank as the postal service, each at 0.36 or below. Such a
    # guess used to be withheld; it is published as the sector alone, labelled
    # low confidence and saying why (2026-12-09).
    guess = {
        "code": "611310",
        "sector_code": "61",
        "confidence": {"sector": sector, "industry_group": sector, "industry": sector},
        "confidence_label": "low" if sector < 0.55 else "medium",
        "basis": [{"code": "611310", "phrases": ["degree programs"], "evidence_urls": [SITE]}],
    }
    monkeypatch.setattr(workflow, "naics_infer", lambda _passages: guess)
    slots = {"activity": [{"quote": "We offer degree programs.", "url": SITE}]}
    run = {"documents": {}, "website": SITE}
    published = workflow.inferred_classification(run, slots)
    if sector >= workflow.MIN_INFERRED_CONFIDENCE:
        assert published is guess
        return
    assert published["code"] == "61"
    assert published["confidence_label"] == "low"
    assert str(sector) in published["low_confidence"]
    assert published["narrowed_from"]["code"] == "611310"


def test_no_industry_is_published_when_no_activity_wording_matched(monkeypatch):
    monkeypatch.setattr(workflow, "naics_infer", lambda _passages: None)
    slots = {"activity": [{"quote": "Welcome.", "url": SITE}]}
    assert workflow.inferred_classification({"documents": {}, "website": SITE}, slots) is None


def test_a_weak_guess_from_the_vocabulary_shortlist_alone_is_not_published(monkeypatch):
    # Prod pre.10: Fifth Third Bank published as 48-49 (transportation) at
    # 0.54, with no activity phrase behind it, only word overlap with titles.
    guess = {
        "code": "491",
        "sector_code": "48-49",
        "confidence": {"sector": 0.54, "industry_group": 0.54, "industry": 0.54},
        "confidence_label": "low",
        "basis": [{"code": "491", "phrases": [], "evidence_urls": []}],
    }
    monkeypatch.setattr(workflow, "naics_infer", lambda _passages: guess)
    slots = {"activity": [{"quote": "Banking, mortgages and payment services.", "url": SITE}]}
    assert workflow.inferred_classification({"documents": {}, "website": SITE}, slots) is None

    # The same score with an activity phrase behind it is published, labelled low.
    guess["basis"][0]["phrases"] = ["mail delivery"]
    assert (
        workflow.inferred_classification({"documents": {}, "website": SITE}, slots)[
            "confidence_label"
        ]
        == "low"
    )


@pytest.mark.parametrize(
    ("confidence", "code", "industry_group"),
    [
        ({"sector": 0.7, "industry_group": 0.34, "industry": 0.34}, "54", None),
        ({"sector": 0.9, "industry_group": 0.6, "industry": 0.4}, "5415", "5415"),
        ({"sector": 0.9, "industry_group": 0.9, "industry": 0.86}, "541512", "5415"),
    ],
)
def test_an_inferred_code_is_only_as_specific_as_its_confidence(
    monkeypatch, confidence, code, industry_group
):
    # Prod, 2026-12-09: three companies published as 541512 at 0.29-0.44
    # within sectors read at 0.58-0.73. The sector was right; the code was not.
    from pheasant_gtm import naics

    guess = {**naics.classification("541512", "inferred"), "confidence": confidence}
    monkeypatch.setattr(workflow, "naics_infer", lambda _passages: guess)
    slots = {"activity": [{"quote": "We design computer systems.", "url": SITE}]}
    published = workflow.inferred_classification({"documents": {}, "website": SITE}, slots)
    assert published["code"] == code
    assert published["sector_code"] == "54"
    assert (published.get("sub_industry") is None) is (code == "54")
    if industry_group:
        assert published["code"].startswith(industry_group)
    if code != "541512":
        assert published["narrowed_from"]["code"] == "541512"
        level = "sector" if code == "54" else "industry_group"
        assert published["confidence"]["industry"] == confidence[level]


def test_the_naics_review_reads_the_company_pages_when_no_field_states_its_activity(
    monkeypatch,
):
    # Prod, 2026-12-09: two companies were never asked about, because no
    # observed field stated their activity, and the rules guessed instead.
    monkeypatch.setattr(workflow, "resolve", lambda *_args: {})
    lines = [
        ("We discover, develop and manufacture pharmaceutical medicines for diabetes.", SITE),
        ("Short line", SITE),
    ]
    monkeypatch.setattr(workflow, "activity_passages", lambda _run, _slots: lines)
    run = {"request": {}, "candidates": [], "as_of": "2026-12-09", "company": "Novo"}
    workflow._review_naics(run, [], None)
    review = run["naics_review"]
    assert review["status"] == "shortlisted" and review["options"]
    assert any(option["code"].startswith("3254") for option in review["options"])
    assert review["source_urls"] == [SITE]
