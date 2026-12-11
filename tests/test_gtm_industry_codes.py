"""A company's industry from what registries and reference works say it is:
the SEC's SIC code mapped to NAICS, Wikidata's description and the opening of
its Wikipedia article, ahead of a guess from its own pages."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("pheasant_gtm")

from pheasant_gtm import context, naics, registries, sic, sources, worker, workflow  # noqa: E402
from pheasant_gtm.catalog import Acquisition  # noqa: E402

SITE = "https://www.example-grid.test/"
CIK = "0000000042"


def test_every_mapped_sic_names_a_2022_naics_code():
    titles = naics.titles()
    assert not [code for code in sic.SIC_TO_NAICS.values() if code not in titles]
    assert {
        "2911": "324110",
        "7372": "513210",
        "4731": "488510",
        "6022": "522110",
        "3531": "333120",
        "2834": "325412",
        "6531": "531210",
    }.items() <= {key: sic.naics(key)[0] for key in sic.SIC_TO_NAICS}.items()
    assert sic.naics("4911") == ("2211", "industry")
    assert sic.naics("4959") == ("562", "industry")
    # A SIC without its own entry says its sector, where its major group sits
    # wholly inside one; one that says only "services, not elsewhere
    # classified", or publishing (which NAICS splits off manufacturing), none.
    assert sic.naics("3999") == ("31-33", "sector")
    assert sic.naics("7389") is None
    assert sic.naics("2799") is None
    assert sic.naics(None) is None and sic.naics("49") is None and sic.naics("ab12") is None


def _item(qid, label, *aliases):
    return {"qid": qid, "label": label, "aliases": list(aliases), "ids": {}}


def test_the_company_is_the_item_named_like_it_among_those_sharing_its_website():
    # Prod, 2026-12-09: microsoft.com is also the official website of Windows
    # Mail and MSX BASIC, and chevron.com of Chevron's national subsidiaries;
    # every such company was left with no registry record at all.
    products = [_item("Q1", "Windows Mail"), _item("Q2", "MSX BASIC")]
    company = _item("Q3", "Microsoft")
    assert registries.chosen_items([*products, company], "Microsoft") == [company]
    parent = _item("Q4", "Chevron Corporation")
    subsidiaries = [_item("Q5", "Chevron (Netherlands)"), _item("Q6", "Chevron U.S.A Inc.")]
    assert registries.chosen_items([*subsidiaries, parent], "Chevron") == [parent]
    novo = _item("Q7", "Novo", "Novo Nordisk", "Novo Nordisk A/S")
    swiss = _item("Q8", "Novo Nordisk (Switzerland)")
    assert registries.chosen_items([swiss, novo], "Novo Nordisk") == [novo]
    # A national subsidiary alone is not the company.
    subsidiary = _item("Q9", "Tyson Foods (United Kingdom)")
    assert registries.chosen_items([subsidiary], "Tyson Foods") == []
    # One item under another name is still the company that names the site.
    grid = _item("Q10", "Midcontinent Independent System Operator", "MISO")
    assert registries.chosen_items([grid], "MISO Energy") == [grid]
    # Several, none named: all of them, for the crosswalk to report.
    assert registries.chosen_items(products, "Microsoft") == products
    assert registries.chosen_items([*products, company], "Microsoft", qid="Q2") == [products[1]]


def test_the_crosswalk_asks_for_the_most_described_items_first_and_keeps_that_order():
    task = registries._crosswalk_task("example-grid.test")
    assert "ORDER+BY+DESC" in task["url"] and "sitelinks" in task["url"]
    packet = {
        "results": {
            "bindings": [
                {"item": {"value": f"http://www.wikidata.org/entity/{qid}"}}
                for qid in ("Q90", "Q12", "Q90", "Q5")
            ]
        }
    }
    assert registries.parse(json.dumps(packet), "wikidata_search", "", "2026-12-09") == {
        "ids": ["Q90", "Q12", "Q5"]
    }


def _claim(value):
    return [{"rank": "normal", "mainsnak": {"datavalue": {"value": value}}}]


def _registry_run(monkeypatch, *, sic_code="4911", failures=None):
    monkeypatch.setenv("PHEASANT_GTM_SEC_USER_AGENT", "Fixture team operations@example.test")
    monkeypatch.setattr(
        registries,
        "parse_in_sandbox",
        lambda operation, **payload: worker._dispatch({"operation": operation, **payload}),
    )
    bodies = {
        "wikidata_search": {
            "results": {
                "bindings": [
                    {"item": {"value": "http://www.wikidata.org/entity/" + qid}}
                    for qid in ("Q2", "Q1")
                ]
            }
        },
        "wikidata": {
            "entities": {
                "Q1": {
                    "claims": {"P856": _claim(SITE)},
                    "labels": {"en": {"value": "Example Grid Outage Map"}},
                },
                "Q2": {
                    "claims": {"P856": _claim(SITE), "P5531": _claim(CIK)},
                    "labels": {"en": {"value": "Example Grid Corporation"}},
                    "descriptions": {"en": {"value": "American electric utility"}},
                    "sitelinks": {"enwiki": {"title": "Example Grid"}},
                },
            }
        },
        "edgar": {
            "cik": 42,
            "name": "Example Grid Corporation",
            "sic": sic_code,
            "sicDescription": "Electric Services",
            "addresses": {"business": {"city": "Carmel", "stateOrCountry": "IN"}},
        },
        "edgar_revenue": {"cik": 42, "units": {}},
        "wikipedia": {
            "query": {
                "pages": [
                    {
                        "title": "Example Grid",
                        "extract": "Example Grid Corporation is an American electric utility.\n"
                        "It serves Indiana.\n\nHistory\nFounded in 1912.",
                    }
                ]
            }
        },
    }
    failures = failures or {}

    def get(task):
        if failures.get(task["source"]):
            raise failures[task["source"]].pop(0)
        return json.dumps(bodies[task["source"]])

    monkeypatch.setattr(registries, "_get", get)
    run = {"as_of": "2026-12-09", "documents": {}, "website": SITE, "company": "Example Grid"}
    for _ in range(16):
        if not registries.step(run, Acquisition(registries=True), []):
            break
        if run.pop("next_step_at", None):
            # The run waits out a retry here; the test moves the clock instead.
            for task in run["registry"]["tasks"]:
                task["not_before"] = 0
    return run


def test_the_secs_industry_code_is_the_companys_industry(monkeypatch):
    run = _registry_run(monkeypatch)
    state = run["registry"]
    assert state["identifiers"]["cik"] == CIK and not state["identity_conflicts"]
    # Only the company's own item is recorded, not the product sharing its site.
    items = [record["url"] for record in state["records"] if record["source"] == "wikidata"]
    assert items == ["https://www.wikidata.org/wiki/Q2"]
    # Even over a confident decision proposal from the company's pages.
    run["naics_review"] = {"status": "proposed", "code": "541512", "probability": 0.97}
    published = workflow.inferred_classification(run, {})
    assert published["code"] == "2211" and published["source"] == "registry"
    assert published["method"] == "sec_sic"
    assert published["confidence"] == {"sector": 0.95, "industry_group": 0.85, "industry": 0.85}
    assert published["basis"][0]["sic"] == "4911"
    assert published["basis"][0]["sic_title"] == "Electric Services"
    assert published["basis"][0]["evidence_urls"] == [
        f"https://data.sec.gov/submissions/CIK{CIK}.json"
    ]
    stated = context._classification_confidence(published, "naics_code")
    assert stated["inference"]["sic"] == "4911" and stated["confidence"] == 0.85
    # No decision call is spent on a code the SEC already states.
    run.pop("naics_review")
    run["request"] = {}
    workflow._review_naics(run, [], None)
    assert "naics_review" not in run


def test_a_sic_that_says_only_what_kind_of_filer_it_is_leaves_the_industry_to_the_rest(
    monkeypatch,
):
    run = _registry_run(monkeypatch, sic_code="7389")
    assert workflow.registry_classification(run) is None
    # Wikidata's description and Wikipedia's opening still say what it is.
    published = workflow.inferred_classification(run, {})
    assert published["method"] == "reference"
    assert published["code"] == "221122"


def _wikipedia(text):
    return sources.Document(
        "https://en.wikipedia.org/wiki/Novo_Nordisk",
        "Novo Nordisk - Wikipedia",
        "external",
        text,
        attributed=True,
        origin="en.wikipedia.org",
        acquisition="registry",
    ).dump()


def test_reference_works_outrank_the_companys_pages_for_what_it_is():
    # Prod, 2026-12-09: a pharmaceutical company's pages about university
    # partnerships published it as a college (611310, 0.72).
    page = sources.Document(
        SITE + "about",
        "About us",
        "official",
        "\n".join(
            [
                "We partner with university researchers.",
                "Our college scholarship programme.",
                "Our university partnerships span 40 countries.",
            ]
        ),
        attributed=True,
        origin="www.example-grid.test",
    ).dump()
    record = {
        "source": "wikidata",
        "url": "https://www.wikidata.org/wiki/Q818846",
        "facts": [{"field": "about", "value": "Danish pharmaceutical company"}],
    }
    lead = "Novo Nordisk A/S is a Danish multinational pharmaceutical company.\nIt makes insulin."
    run = {"website": SITE, "registry": {"records": []}, "documents": {page["url"]: page}}
    assert workflow.inferred_classification(run, {})["code"] == "611310"
    run["registry"]["records"].append(record)
    wiki = _wikipedia(lead)
    run["documents"][wiki["url"]] = wiki
    published = workflow.inferred_classification(run, {})
    assert published["code"] == "325412" and published["method"] == "reference"
    # Wikidata and Wikipedia agree: two statements, high confidence.
    assert published["confidence"]["industry"] == 0.8
    assert published["confidence_label"] == "high"
    # One of them alone is medium.
    run["registry"]["records"] = []
    alone = workflow.inferred_classification(run, {})
    assert alone["code"] == "325412" and alone["confidence"]["industry"] == 0.68
    assert alone["confidence_label"] == "medium"
    # The rest of the article is not read as what the company is.
    run["documents"][wiki["url"]] = _wikipedia("Novo Nordisk A/S.\nIt is listed.\nA university.")
    assert workflow.reference_classification(run) is None


def _throttled(code=429, retry_after="7"):
    return sources._http_error(code, {"retry-after": retry_after}, message=f"registry HTTP {code}")


def test_a_registry_that_is_busy_is_asked_again_after_its_wait(monkeypatch):
    # Prod pre.14: a catalog refresh of seventeen companies ran sixteen
    # Wikidata queries at once; the ones refused or timed out were settled as
    # unavailable and those companies lost the reference pages they had held.
    timed_out = sources.FetchError("fetch time budget exhausted", retryable=True)
    failures = {"wikidata_search": [_throttled()], "wikidata": [timed_out]}
    run = _registry_run(monkeypatch, failures=failures)
    state = run["registry"]
    items = [record["url"] for record in state["records"] if record["source"] == "wikidata"]
    assert items == ["https://www.wikidata.org/wiki/Q2"]
    assert any(record["source"] == "wikipedia" for record in state["records"])
    search = next(task for task in state["tasks"] if task["source"] == "wikidata_search")
    assert search["status"] == "read" and search["attempts"] == 1
    assert not state["blocked"]


def test_a_registry_wait_is_a_checkpointed_wait_honouring_retry_after(monkeypatch):
    monkeypatch.setattr(
        registries,
        "_get",
        lambda task: (_ for _ in ()).throw(_throttled(retry_after="7")),
    )
    run = {"as_of": "2026-12-09", "documents": {}, "website": SITE, "company": "Example Grid"}
    assert registries.step(run, Acquisition(registries=True), [])
    task = run["registry"]["tasks"][0]
    assert task["status"] == "pending" and task["attempts"] == 1
    assert 5 < task["not_before"] - registries.time.time() <= 7
    # Nothing is due: the step asks the run to wait until it is, and reads nothing.
    assert registries.step(run, Acquisition(registries=True), [])
    assert run["next_step_at"] == task["not_before"] and task["attempts"] == 1


def test_a_registry_that_stays_busy_or_has_no_record_is_settled(monkeypatch):
    busy = [_throttled() for _ in range(registries.REGISTRY_RETRIES + 1)]
    run = _registry_run(monkeypatch, failures={"wikidata_search": busy})
    search = run["registry"]["tasks"][0]
    assert search["status"] == "unavailable"
    assert search["attempts"] == registries.REGISTRY_RETRIES
    assert "query.wikidata.org" in run["registry"]["blocked"]
    # A missing record is an answer, not a busy registry: settled at once.
    run = _registry_run(monkeypatch, failures={"wikidata_search": [_throttled(404, "")]})
    search = run["registry"]["tasks"][0]
    assert search["status"] == "unavailable" and "attempts" not in search
