"""Offline lifecycle and acquisition regressions for the GTM planner."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

pytest.importorskip("pheasant_gtm")

from pheasant_gtm import (  # noqa: E402
    crawl,
    presentation,
    registries,
    regulatory,
    sources,
    technology,
    web_archive,
    worker,
    workflow,
)
from pheasant_gtm.catalog import Request  # noqa: E402
from pheasant_gtm.naics import titles  # noqa: E402

SITE = "https://example-power.test/"
CAREERS = "https://careers.example-power.test/"
SNAPSHOTS = Path(__file__).parent / "fixtures" / "gtm" / "careers"


def page(links="", *, record=None, body="Example Power operates an electricity market."):
    markup = f'<script type="application/ld+json">{json.dumps(record)}</script>' if record else ""
    return f"<html><title>Example Power</title>{markup}<main><p>{body}</p>{links}</main></html>"


def xml(*urls, index=False):
    outer, inner = ("sitemapindex", "sitemap") if index else ("urlset", "url")
    items = "".join(f"<{inner}><loc>{address}</loc></{inner}>" for address in urls)
    return f'<{outer} xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{items}</{outer}>'


def drive(run, reader=sources.fetch, renderer=None, *, env=None):
    for _ in range(400):
        workflow.advance(run, reader=reader, renderer=renderer, env=env or {}, now=100)
        if run["phase"] == "complete":
            return workflow.profile(run)
        run = json.loads(json.dumps(run))
    pytest.fail("offline crawl did not finish")


@pytest.fixture
def publisher(monkeypatch):
    """Replay the bounded HTTP and parser interfaces without external services."""
    calls = []
    pages = {}

    def request(address, _deadline, headers=None):
        calls.append((address, headers))
        response = pages.get(address, (404, {}, ""))
        if callable(response):
            response = response(headers)
        status, metadata, body = response
        return status, metadata, body.encode()

    monkeypatch.setattr(sources, "_request", request)
    monkeypatch.setattr(
        workflow, "parse_in_sandbox", lambda op, **data: worker._dispatch({"operation": op, **data})
    )
    return calls, pages


def response(body, content_type="text/html"):
    return 200, {"content-type": content_type}, body


def test_regulatory_routes_use_valid_naics_groups():
    assert all(code in titles() for row in regulatory.sources().values() for code in row["naics"])
    assert {row["id"] for row in regulatory.routes("221121")} == {"us_ferc", "us_eia"}
    assert {row["id"] for row in regulatory.routes("481111")} == {"us_bts", "us_dot_air"}
    assert {row["id"] for row in regulatory.routes("522130")} == {"us_ncua"}
    assert {row["id"] for row in regulatory.routes("325412")} == {"us_fda", "us_epa"}
    computer_manufacturing = {row["id"]: row for row in regulatory.routes("334111")}
    assert list(computer_manufacturing) == ["us_epa_electronics", "us_epa"]
    announcement = "https://www.epa.gov/newsreleases/electronics-recycling-award"
    facility = "https://echo.epa.gov/detailed-facility-report?fid=110012345678"
    assert regulatory.matches_url(computer_manufacturing["us_epa"], facility)
    assert not regulatory.matches_url(computer_manufacturing["us_epa"], announcement)
    assert not regulatory.matches_url(
        computer_manufacturing["us_epa"], "https://echo.epa.gov/help/facility-search"
    )
    assert regulatory.matches_url(computer_manufacturing["us_epa_electronics"], announcement)
    headline = "EPA recognizes Example Power for recycling electronics"
    statement = "Example Power received an electronics collection award in 2021."
    record = sources.parse(
        announcement,
        "text/html",
        f"<html><title>{headline} | US EPA</title><h1>{headline}</h1><p>{statement}</p></html>",
        "external",
    )
    proof = regulatory.evidence(
        computer_manufacturing["us_epa_electronics"], record, ["Example Power"], SITE, "2026-12-06"
    )
    assert proof["evidence"]["quote"] == statement
    assert proof["publisher"] == "U.S. Environmental Protection Agency"
    assert regulatory.routes("48-49") == []
    assert regulatory.routes("999999") == []


@pytest.mark.parametrize("operator_code", [True, False])
def test_naics_routes_public_records_without_promoting_their_scope(
    monkeypatch, publisher, operator_code
):
    calls, pages = publisher
    agency = "https://www.ferc.gov/"
    eia = "https://www.eia.gov/"
    docket = agency + "dockets/example-power"
    redirect = agency + "not-a-docket"
    unrelated = eia + "electricity/other-power"
    spoof = "https://ferc.gov.example.test/dockets/example-power"
    quote = "Example Power operates a regional electricity market under a transmission tariff."
    pages.update(
        {
            SITE: response(
                page(
                    body="Welcome to Example Power."
                    if operator_code
                    else "Example Power lists NAICS code 221121."
                )
            ),
            docket: response(
                page(body=quote).replace(
                    "<title>Example Power</title>", "<title>Example Power docket</title>"
                )
            ),
            redirect: (302, {"location": spoof}, ""),
            unrelated: response(
                page(body="Other Power filed an unrelated transmission report.").replace(
                    "<title>Example Power</title>", "<title>Other Power</title>"
                )
            ),
        }
    )
    queries = []

    class Searcher:
        name = "test"

        def search(self, query, **_kwargs):
            queries.append(query)
            if query.startswith("site:ferc.gov "):
                return [spoof, docket, redirect, agency + "file.pdf"]
            return [unrelated] if query.startswith("site:eia.gov ") else []

    request = Request(
        company="Example Power",
        website=SITE,
        naics_code="221121" if operator_code else None,
        job_limit=0,
    )
    result = drive(workflow.initialize(request), env={"searcher": Searcher()})
    plan = result["regulatory"]
    assert result["classification"]["code"] == plan["classification"]["code"] == "221121"
    assert plan["classification"]["source"] == ("operator" if operator_code else "reported")
    assert [row["evidence"]["quote"] for row in plan["records"]] == [quote]
    assert plan["records"][0]["evidence"]["source"] == "regulator"
    assert plan["records"][0]["evidence"]["url"] == docket
    assert plan["records"][0]["evidence"]["start"] >= 0
    assert result["coverage"]["regulatory"]["status"] == "found"
    assert result["description"] == quote
    assert result["description_slots"]["activity"][0]["url"] == docket
    assert result["fields"]["legal_name"]["status"] != "observed"
    assert sum("site:ferc.gov " in query for query in queries) == 1
    assert not any(address == spoof or address.endswith(".pdf") for address, _ in calls)
    assert [row["acquisition"] for row in result["source_outcomes"] if row["url"] == docket] == [
        "regulatory"
    ]

    offline = drive(workflow.initialize(request.model_copy(update={"search": False})))
    assert offline["regulatory"]["sources"]
    assert offline["coverage"]["regulatory"]["status"] == "not_searched"


@pytest.mark.parametrize(
    ("company", "origin", "index", "jobs", "count"),
    [
        (
            "miso",
            "https://careers.misoenergy.org/",
            "sitemaps/index.xml",
            "sitemaps/jobs_1.xml",
            96,
        ),
        ("republic", "https://careers.rjet.com/", "sitemap.xml", "jobs/sitemap.xml", 48),
    ],
)
def test_recorded_job_inventory(company, origin, index, jobs, count):
    robots = (SNAPSHOTS / f"{company}-robots.txt").read_text(encoding="utf-8")
    assert origin + index in sources.sitemap_directives(robots, origin)
    children = sources.sitemap(
        origin + index, (SNAPSHOTS / f"{company}-index.xml").read_text(encoding="utf-8")
    )
    assert children["kind"] == "sitemapindex" and origin + jobs in children["urls"]
    postings = sources.sitemap(
        origin + jobs, (SNAPSHOTS / f"{company}-jobs.xml").read_text(encoding="utf-8")
    )
    assert postings["kind"] == "urlset" and not postings["truncated"]
    assert len(postings["urls"]) == count
    assert all(crawl.page_type(address) == "posting" for address in postings["urls"])


def test_recorded_microsoft_robots_allows_careers_without_a_sitemap():
    origin = "https://apply.careers.microsoft.com/"
    robots = (SNAPSHOTS / "microsoft-robots.txt").read_text(encoding="utf-8")
    assert not sources.sitemap_directives(robots, origin)
    assert sources._allowed(robots, origin + "careers")
    assert not sources._allowed(robots, origin + "private")


@pytest.mark.parametrize(("page_limit", "minimum_jobs"), [(80, 61), (100, 80)])
def test_coverage_caps_archive_and_reads_nested_jobs_inventory(publisher, page_limit, minimum_jobs):
    calls, pages = publisher
    meetings = [SITE + f"news/2023/technical-study-task-force/topic-{i}/" for i in range(85)]
    jobs = [CAREERS + f"opaque-posting-{i}/" for i in range(96)]
    listing = CAREERS + "careers/"
    sitemap_index = CAREERS + "indices/parent.xml"
    job_map = CAREERS + "indices/sitemap-jobs.xml"
    repeated = [SITE + f"leadership/bio-{i}/" for i in range(36)] + [
        CAREERS + f"job-family/department-{i}/jobs/" for i in range(36)
    ]
    pages.update(
        {
            SITE: response(page(f'<footer><a href="{listing}">Careers</a></footer>')),
            SITE + "sitemap.xml": response(
                xml(*meetings, *repeated, SITE + "about", SITE + "pricing"), "text/xml"
            ),
            SITE + "about": response(
                page(body="Example Power coordinates electric grid operations.")
            ),
            SITE + "pricing": response(page(body="Our products include network planning tools.")),
            CAREERS + "robots.txt": response(
                f"User-agent: *\nDisallow: /private\nSitemap: {sitemap_index}\n"
                "Sitemap: https://unrelated.example/jobs.xml\n",
                "text/plain",
            ),
            listing: response(page(body="Search roles at Example Power.")),
            sitemap_index: response(xml(job_map, sitemap_index, index=True), "text/xml"),
            job_map: response(xml(*jobs), "text/xml"),
            **{address: response(page()) for address in meetings},
            **{address: response(page(body="Explore this section.")) for address in repeated},
            **{
                address: response(
                    page(
                        record={
                            "@type": "JobPosting",
                            "identifier": {"value": f"REQ-{i}"},
                            "title": "Systems Engineer",
                            "hiringOrganization": {"name": "Example Power"},
                            "description": "<p>Maintain the energy management system.</p>",
                            "applyUrl": f"https://recruiting.ultipro.com/EXAMPLE/jobs/{i}",
                        }
                    )
                )
                for i, address in enumerate(jobs)
            },
        }
    )
    result = drive(
        workflow.initialize(
            Request(website=SITE, depth="deep", search=False, page_limit=page_limit)
        )
    )
    counts = Counter(address for address, _ in calls)
    coverage = result["crawl_coverage"]
    assert coverage["job_urls_by_sitemap"] == {job_map: 96}
    assert coverage["attempts_by_type"].get("archive", 0) <= 12
    assert coverage["attempts_by_type"]["posting"] >= minimum_jobs
    assert coverage["collection_budget_used"] <= page_limit
    assert counts[sitemap_index] == counts[job_map] == counts[CAREERS + "robots.txt"] == 1
    assert not any("unrelated.example" in address for address, _ in calls)
    assert result["research"]["collection_attempts"] == sum(coverage["attempts_by_type"].values())
    assert counts[SITE + "about"] == counts[SITE + "pricing"] == 1
    assert len(result["signals"]["jobs"]) == coverage["attempts_by_type"]["posting"]
    assert all(row["ats"] == "UKG Pro" and row["identifier"] for row in result["signals"]["jobs"])


def test_static_details_gate_employer_expiry_and_duplicate_identifiers(publisher):
    _, pages = publisher
    inventory = CAREERS + "jobs/sitemap.xml"
    detail_urls = [CAREERS + f"jobs/{name}" for name in ("a", "b", "c", "d", "e")]
    guid = "11111111AAAA4444BBBB222222222222"
    static_posting = f"{CAREERS}city/title/{guid}/job/"
    static_json = f"https://microsites.dejobs.org/careers-example-power-test/data/{guid}.json"
    pages.update(
        {
            SITE: response(page(f'<a href="{CAREERS}">Careers</a>')),
            CAREERS + "sitemap.xml": response(xml(inventory, index=True), "text/xml"),
            inventory: response(xml(*detail_urls, static_posting), "text/xml"),
            CAREERS: response(
                page().replace("<title>Example Power</title>", "<title>Home | Grid Careers</title>")
            ),
            static_posting: response(
                page(
                    '<script>window.__NUXT__.config = {"public":{"job-folder":'
                    '"careers-example-power-test"}}</script><script src="/app.js"></script>',
                    body="",
                )
            ),
            static_json: response(
                json.dumps(
                    {
                        "title_exact": "Dispatcher",
                        "html_description": (
                            "<p>Operate the regional transmission network.</p>"
                            "<p hidden>Use an unsupported technology.</p>"
                        ),
                        "apply_info": "https://recruiting.ultipro.com/EXAMPLE/jobs/6",
                        "company_exact": "Grid Careers",
                        "guid": guid,
                    }
                ),
                "application/json",
            ),
        }
    )
    for i, address in enumerate(detail_urls):
        pages[address] = (
            response(
                page(
                    record={
                        "@type": "JobPosting",
                        "identifier": {"value": "duplicate"},
                        "title": "Engineer",
                        "hiringOrganization": {
                            "name": "Other Employer" if i == 0 else "Example Power"
                        },
                        "description": "<p>Maintain regional transmission infrastructure.</p>",
                        **({"validThrough": "2020-01-01"} if i == 1 else {}),
                    }
                )
            )
            if i < 4
            else (410, {}, "")
        )
    result = drive(workflow.initialize(Request(website=SITE, page_limit=80, search=False)))
    assert {row["identifier"] for row in result["signals"]["jobs"]} == {"duplicate", guid}
    assert any(row["acquired_from"] == static_json for row in result["source_outcomes"])
    assert any(
        row["identifier"] == guid and row["ats"] == "UKG Pro" for row in result["signals"]["jobs"]
    )
    assert all("unsupported technology" not in row["excerpt"] for row in result["signals"]["jobs"])
    assert any(issue.get("status") == 410 for issue in result["exceptions"])


def test_reuses_a_verified_job_asset_layout_and_falls_back_to_the_detail_page(publisher):
    calls, pages = publisher
    sitemap = CAREERS + "jobs/sitemap.xml"
    jobs = [f"{CAREERS}city/role-{index}/{index:032x}/job/" for index in range(1, 5)]
    assets = [sources.directemployers_job_data(job) for job in jobs]
    records = [
        {
            "title_exact": f"Dispatcher {index}",
            "company_exact": "Example Power",
            "html_description": "<p>Operate the regional transmission network.</p>",
            "guid": f"dispatch-{index}",
        }
        for index in range(1, 4)
    ]
    pages.update(
        {
            SITE: response(page(f'<a href="{CAREERS}">Careers</a>')),
            CAREERS: response(page()),
            CAREERS + "sitemap.xml": response(xml(sitemap, index=True), "text/xml"),
            sitemap: response(xml(*jobs), "text/xml"),
            jobs[0]: response(
                page(
                    '<script>window.__NUXT__.config = {"public":{"job-folder":'
                    '"careers-example-power-test"}}</script><script src="/app.js"></script>',
                    body="",
                )
            ),
            assets[0]: response(json.dumps(records[0]), "application/json"),
            assets[1]: response(json.dumps(records[1]), "application/json"),
            assets[2]: (404, {}, ""),
            assets[3]: response(json.dumps(records[1]), "application/json"),
            jobs[2]: response(
                page(
                    record={
                        "@type": "JobPosting",
                        "title": records[2]["title_exact"],
                        "identifier": {"value": records[2]["guid"]},
                        "hiringOrganization": {"name": records[2]["company_exact"]},
                        "description": records[2]["html_description"],
                    }
                )
            ),
        }
    )
    result = drive(workflow.initialize(Request(website=SITE, urls=[jobs[0]], search=False)))
    requests = [address for address, _ in calls]
    assert requests.count(jobs[0]) == requests.count(assets[0]) == 1
    assert requests.count(assets[1]) == 1 and jobs[1] not in requests
    assert requests.index(assets[2]) < requests.index(jobs[2])
    assert requests.count(assets[3]) == 1 and jobs[3] not in requests
    assert result["crawl_coverage"]["posting_outcomes"]["duplicate posting"] == 1
    assert {row["identifier"] for row in result["signals"]["jobs"]} == {
        record["guid"] for record in records
    }


def test_one_listing_render_and_429_refuses_other_requests_on_host(publisher):
    calls, pages = publisher
    listing = CAREERS + "careers"
    other_listing = CAREERS + "careers/search"
    denied = CAREERS + "careers/job/100"
    other_job = CAREERS + "careers/job/200"
    pages.update(
        {
            SITE: response(page(f'<a href="{listing}">Careers</a>')),
            SITE + "sitemap.xml": response(xml(), "application/xml"),
            CAREERS + "sitemap.xml": response(xml(), "application/xml"),
            CAREERS + "robots.txt": response("User-agent: *\nAllow: /careers\n", "text/plain"),
            listing: response(page("<script src='/app.js'></script>", body="")),
            other_listing: response(page("<script src='/app.js'></script>", body="")),
            denied: (429, {"retry-after": "3"}, ""),
        }
    )
    renders = []

    def render(address, _robots):
        renders.append(address)
        return (
            address,
            "text/html",
            page(
                f'<a href="{denied}">Engineer</a><a href="{other_job}">Engineer</a>'
                f'<a href="{other_listing}">Search</a>'
            ),
        )

    result = drive(
        workflow.initialize(Request(website=SITE, depth="deep", search=False)),
        renderer=render,
    )
    coverage = result["crawl_coverage"]
    assert renders == [listing]
    counts = Counter(address for address, _ in calls)
    assert counts[denied] == 1 and not counts[other_job]
    assert coverage["rate_limited_hosts"] == {"careers.example-power.test": denied}
    assert result["research"]["collection_attempts"] == 5
    assert not result["signals"]["jobs"]
    assert denied not in json.dumps(presentation.summary(result))


def test_planner_prefers_unfilled_types_and_caps_url_templates():
    def task(address, kind, attempts=0, novel=0):
        return {
            "url": SITE + address,
            "role": "official",
            "page_type": kind,
            "priority": 70,
            "attempts": attempts,
            "novel_evidence": novel,
        }

    archive_crawl = [task(f"news/2023/meeting-{i}", "archive", 1) for i in range(12)]
    products = [task(f"products/platform-{i}", "products", 1) for i in range(3)]
    about = task("about", "about")
    next_product = task("products/platform-4", "products")
    next_archive = task("meetings/old-agenda", "archive")
    assert crawl.rank([*archive_crawl, *products], [next_archive, next_product, about], 80) == [
        about,
        next_product,
    ]
    assert crawl.page_type(SITE + "news/technically-superior") == "release"
    assert crawl.page_type(SITE + "careering") == "other"
    productive = [task(f"products/platform-{i}", "products", 1, novel=1) for i in range(30)]
    assert crawl.rank(productive, [next_product], 80) == [next_product]
    assert crawl.rank([*productive, *archive_crawl], [next_archive], 80) == []

    postings = [task(f"jobs/{i}", "posting", 1, novel=int(i < 50)) for i in range(52)]
    next_posting = task("jobs/52", "posting")
    next_leader = task("leadership/director", "leadership")
    completed = [*postings, task("leadership", "leadership", 1, novel=1)]
    assert crawl.rank(
        completed,
        [next_leader, next_posting],
        100,
        confirmed_job_hosts=frozenset({"example-power.test"}),
    ) == [next_posting, next_leader]


def test_technology_mcp_abstains_on_market_and_unqualified_acronyms():
    settings = {"kind": "official", "path": "/technology", "first_party": True}
    assert not technology.technologies("We calculate the Spin MCP payment.", **settings)
    assert not technology.technologies("We use MCP.", **settings)
    assert not technology.technologies(
        "We validate the settlement against the MCP.",
        document="The Market Clearing Price (MCP) is the clearing price for reserves.",
        **settings,
    )
    assert technology.technologies("We deploy MCP servers in production.", **settings) == {
        "Model Context Protocol": "internal_use",
    }


def test_public_workable_board_and_negotiated_posting(publisher):
    calls, pages = publisher
    board = "https://www.workable.com/api/accounts/example?details=true"
    posting = CAREERS + "jobs/123"
    pages.update(
        {
            SITE: response(
                page(
                    '<a href="https://apply.workable.com/example/">Open positions</a>'
                    f'<a href="{posting}">Engineer</a>'
                )
            ),
            SITE + "sitemap.xml": response(xml(), "application/xml"),
            CAREERS + "sitemap.xml": response(xml(), "application/xml"),
            board: response(
                json.dumps(
                    {
                        "jobs": [
                            {
                                "id": "workable-12",
                                "title": "Technician",
                                "url": "https://apply.workable.com/j/123/",
                                "application_url": "https://apply.workable.com/j/123/apply/",
                                "description": "Maintain the onsite meter network.",
                            }
                        ]
                    }
                ),
                "application/json",
            ),
            posting: lambda headers: (
                response(
                    json.dumps(
                        {
                            "jobPostingInfo": {
                                "title": "Grid Engineer",
                                "jobDescription": "Maintain the power system model.",
                                "jobReqId": "grid-1",
                            }
                        }
                    ),
                    "application/json",
                )
                if headers and headers.get("Accept") == "application/json"
                else response(page("<script src='/app.js'></script>", body=""))
            ),
        }
    )
    result = drive(
        workflow.initialize(Request(website=SITE, search=False)),
        renderer=lambda *_: pytest.fail("structured posting data must be used before render"),
    )
    assert {(row["title"], row["ats"]) for row in result["signals"]["jobs"]} == {
        ("Technician", "Workable"),
        ("Grid Engineer", None),
    }
    assert [headers for address, headers in calls if address == posting] == [
        None,
        {"Accept": "application/json"},
    ]


def test_pages_in_another_language_are_not_read_for_the_company_profile():
    home = "https://www.example-power.test/us-en"
    assert crawl.other_language(SITE + "de/services", home)
    assert crawl.other_language(SITE + "de-de/services", home)
    assert crawl.other_language(SITE + "mx-es/industries", home)
    assert not crawl.other_language(SITE + "gb-en/services", home)
    assert not crawl.other_language(SITE + "no-en/services", home)
    assert not crawl.other_language(SITE + "us-en/services", home)
    # Ordinary paths that happen to be two letters stay readable.
    assert not crawl.other_language(SITE + "it/managed-services", home)
    assert not crawl.other_language(SITE + "ai/platform", home)
    # A site in its own language keeps it, and English beside it.
    assert not crawl.other_language(SITE + "de/leistungen", SITE + "de-de")
    assert not crawl.other_language(SITE + "en/services", SITE + "de-de")
    assert crawl.other_language(SITE + "fr/services", SITE + "de-de")
    assert crawl.other_language(SITE + "de/services", SITE)

    run = {
        "website": home,
        "as_of": "2026-12-07",
        "request": {"page_limit": 40},
        "tasks": [],
    }
    workflow._discover_page(run, SITE + "de/services")
    workflow._discover_page(run, SITE + "us-en/services")
    workflow._discover_page(run, SITE + "de-de/careers")
    assert [(task["url"], task["role"]) for task in run["tasks"]] == [
        (SITE + "us-en/services", "official"),
        (SITE + "de-de/careers", "jobs"),
    ]


@pytest.mark.parametrize("status", [401, 403, 404, 410, 451])
def test_an_unavailable_robots_file_is_no_rules(publisher, status):
    # RFC 9309 2.3.1.3: a bot wall answering 403 for robots.txt said nothing
    # about the pages, and the first version read it as "disallow everything".
    calls, pages = publisher
    pages[SITE + "robots.txt"] = (status, {}, "Access Denied")
    pages[SITE + "about"] = response(page())
    final, _content, text = sources.fetch(SITE + "about", {})
    assert final == SITE + "about" and "Example Power" in text
    assert [address for address, _ in calls] == [SITE + "robots.txt", SITE + "about"]


@pytest.mark.parametrize("status", [429, 500, 503])
def test_an_unreachable_robots_file_reads_no_page(publisher, status):
    calls, pages = publisher
    pages[SITE + "robots.txt"] = (status, {}, "")
    pages[SITE + "about"] = response(page())
    with pytest.raises(sources.FetchError):
        sources.fetch(SITE + "about", {})
    assert [address for address, _ in calls] == [SITE + "robots.txt"]


def drive_clock(run, *, start=100.0):
    """Drive a run whose waits pass: the clock moves to each retry window."""
    now = start
    for _ in range(400):
        workflow.advance(run, reader=sources.fetch, renderer=None, env={}, now=now)
        if run["phase"] == "complete":
            return run
        now = max(now, run.get("next_step_at") or now)
        run = json.loads(json.dumps(run))
    pytest.fail("offline crawl did not finish")


@pytest.fixture
def clocked(monkeypatch, publisher):
    """The publisher fixture, with the run's clock recorded beside each request."""
    calls, pages = publisher
    timed = []
    original = sources._request

    def request(address, deadline, headers=None):
        timed.append((address, headers or {}, workflow._now()))
        return original(address, deadline, headers)

    monkeypatch.setattr(sources, "_request", request)
    return timed, pages


@pytest.mark.parametrize(
    ("robots", "delay"),
    [
        ("User-agent: *\nCrawl-delay: 5\nDisallow: /private\n", 5.0),
        ("User-agent: PheasantResearch\nCrawl-delay: 2\n\nUser-agent: *\nCrawl-delay: 30\n", 2.0),
        ("User-agent: *\nCrawl-delay: soon\n", None),
        ("User-agent: *\nCrawl-delay: 9000\n", 120.0),
        ("User-agent: other\nCrawl-delay: 5\n", None),
        ("", None),
    ],
)
def test_crawl_delay_is_read_from_the_group_that_names_this_crawler(robots, delay):
    from pheasant_gtm import robots as policy

    assert policy.crawl_delay(robots) == delay
    # The delay line is not a rule: what it sits beside still decides access.
    assert policy.allowed(robots, SITE + "private/x") is ("/private" not in robots)


def test_a_site_crawl_delay_spaces_every_request_to_it(clocked):
    timed, pages = clocked
    pages.update(
        {
            SITE + "robots.txt": response("User-agent: *\nCrawl-delay: 7\n", "text/plain"),
            SITE: response(page(f'<a href="{SITE}about">About</a><a href="{SITE}team">Team</a>')),
            SITE + "about": response(page(body="Example Power is a utility.")),
            SITE + "team": response(page(body="Our leadership team.")),
        }
    )
    drive_clock(workflow.initialize(Request(website=SITE, search=False)))
    times = [at for address, _headers, at in timed if not address.endswith("robots.txt")]
    assert len(times) >= 3
    assert all(later - earlier >= 7 for earlier, later in zip(times, times[1:], strict=False))


def test_a_refused_page_is_asked_again_carefully_from_the_page_that_linked_it(clocked):
    timed, pages = clocked
    about = SITE + "about"
    refusals = iter([(403, {}, "")])

    def refuse_once(_headers):
        return next(refusals, response(page(body="Example Power is a utility.")))

    pages.update(
        {
            SITE: response(page(f'<a href="{about}">About us</a>')),
            about: refuse_once,
        }
    )
    run = drive_clock(workflow.initialize(Request(website=SITE, search=False)))

    asked = [(headers, at) for address, headers, at in timed if address == about]
    assert len(asked) == 2
    (first, refused_at), (second, again_at) = asked
    assert "Referer" not in first and "User-Agent" not in first
    # A person's second look: a minute later, arriving from the home page.
    assert again_at - refused_at >= workflow.CAREFUL_COOLDOWN_SECONDS
    assert second["Referer"] == SITE
    assert second["Accept-Language"].startswith("en")
    assert run["documents"][about]["attributed"]
    task = next(task for task in run["tasks"] if task["url"] == about)
    assert task["outcome"] != "publisher refused"
    assert "example-power.test" not in run.get("refused_hosts", {})
    # The host stays careful: whatever it is asked next is spaced like a reader.
    later = [at for address, _h, at in timed if at > again_at and "robots" not in address]
    assert all(at - again_at >= workflow.CAREFUL_GAP_SECONDS[0] for at in later)


def test_a_site_that_refuses_every_request_is_left_alone_after_one_careful_try(clocked):
    timed, pages = clocked
    pages.update({SITE: (403, {}, "")})

    run = drive_clock(workflow.initialize(Request(website=SITE, search=False)))

    asked = [at for address, _headers, at in timed if address == SITE]
    assert len(asked) == 2, "the home page is asked once, and once more carefully"
    assert asked[1] - asked[0] >= workflow.CAREFUL_COOLDOWN_SECONDS
    assert run["refused_hosts"] == {"example-power.test": SITE}
    home = next(task for task in run["tasks"] if task["url"] == SITE)
    assert home["outcome"] == "publisher refused"
    coverage = workflow.profile(run)["crawl_coverage"]
    assert coverage["refused_hosts"] == {"example-power.test": SITE}


ARTICLE = (
    "Example Power is an American electricity market operator headquartered in Carmel, "
    "Indiana. It runs the wholesale power market for fifteen states.\n\n\n"
    "History\n\nThe company was founded in 1998 by a group of utilities.\n\n"
    "References\n\nA citation the description must not read."
)


def registry_network(monkeypatch, entities, *, article=ARTICLE):
    """Wikidata and Wikipedia answering beside a publisher fixture."""
    from urllib.parse import parse_qs, urlsplit

    publisher = sources._request
    asked = []
    monkeypatch.setattr(
        registries,
        "parse_in_sandbox",
        lambda op, **data: worker._dispatch({"operation": op, **data}),
    )

    def network(address, deadline, headers=None):
        parts = urlsplit(address)
        if parts.hostname in {"query.wikidata.org", "www.wikidata.org", "en.wikipedia.org"}:
            asked.append((parts.hostname, parse_qs(parts.query)))
            assert headers["User-Agent"].startswith("PheasantResearch/1.0 (")
        if parts.hostname == "query.wikidata.org":
            rows = [{"item": {"value": "http://www.wikidata.org/entity/" + q}} for q in entities]
            packet = {"results": {"bindings": rows}}
        elif parts.hostname == "www.wikidata.org":
            wanted = parse_qs(parts.query)["ids"][0].split("|")
            packet = {"entities": {q: entities[q] for q in wanted if q in entities}}
        elif parts.hostname == "en.wikipedia.org":
            title = parse_qs(parts.query)["titles"][0]
            packet = {"query": {"pages": [{"title": title, "extract": article}]}}
        else:
            return publisher(address, deadline, headers)
        return 200, {"content-type": "application/json"}, json.dumps(packet).encode()

    monkeypatch.setattr(sources, "_request", network)
    return asked


def wikidata(label, site=SITE, article=None):
    return {
        "claims": {
            "P856": [{"rank": "normal", "mainsnak": {"datavalue": {"value": site}}}],
        },
        "labels": {"en": {"value": label}},
        "descriptions": {"en": {"value": "electricity market operator"}},
        **({"sitelinks": {"enwiki": {"title": article}}} if article else {}),
    }


def test_a_site_that_refuses_crawlers_is_identified_and_read_from_its_registries(
    clocked, monkeypatch
):
    """Prod pre.10: Caterpillar, Chevron and Mayo Clinic answered 403, C.H.
    Robinson's robots.txt disallowed the crawler, and each was left
    unresolved and described from nothing. Wikidata says whose official
    website the domain is; its Wikipedia article is the page to read."""

    timed, pages = clocked
    pages.update({SITE: (403, {}, "")})
    asked = registry_network(
        monkeypatch,
        {
            "Q42": wikidata("Example Power", article="Example Power"),
            "Q43": wikidata("Example Power Foundation", article="Example Power Foundation"),
        },
    )
    target = Request(
        company="Example Power",
        website=SITE,
        search=False,
        acquisition={"registries": True, "follow_links": False},
    )
    run = drive_clock(workflow.initialize(target))

    assert len([address for address, _h, _at in timed if address == SITE]) == 2
    assert run["identity"]["status"] == "matched"
    selected = run["identity"]["selected"]
    assert selected["evidence"] == "official website on Wikidata"
    assert selected["registry"] == "https://www.wikidata.org/wiki/Q42"
    assert run["website"] == SITE
    article = run["documents"]["https://en.wikipedia.org/wiki/Example_Power"]
    assert article["attributed"] and article["acquisition"] == "registry"
    assert "headquartered in Carmel" in article["text"]
    assert "must not read" not in article["text"] and "\n\n\n" not in article["text"]
    # The label chose between the two items naming the domain; only its article is read.
    assert [query["titles"] for host, query in asked if host == "en.wikipedia.org"] == [
        ["Example Power"]
    ]
    published = {page["url"] for page in web_archive.admitted(workflow.docs(run), {}).values()}
    assert "https://en.wikipedia.org/wiki/Example_Power" in published
    assert SITE not in published, "nothing was read from the site"


@pytest.mark.parametrize(
    "entities",
    [
        {},
        {"Q42": wikidata("Example Power", site="https://other.test/")},
        {"Q42": wikidata("Example Grid"), "Q43": wikidata("Example Wires")},
    ],
)
def test_a_refused_site_stays_unresolved_without_one_registry_entity_for_it(
    clocked, monkeypatch, entities
):
    _timed, pages = clocked
    pages.update({SITE: (403, {}, "")})
    registry_network(monkeypatch, entities)
    target = Request(
        company="Example Power", website=SITE, search=False, acquisition={"registries": True}
    )
    run = drive_clock(workflow.initialize(target))
    assert run["identity"]["status"] == "unresolved"
    assert not any("wikipedia.org" in address for address in run["documents"])


def test_registries_read_wikipedia_for_a_company_whose_site_answers(clocked, monkeypatch):
    _timed, pages = clocked
    pages.update({SITE: response(page())})
    registry_network(monkeypatch, {"Q42": wikidata("Example Power", article="Example Power")})
    target = Request(
        company="Example Power",
        website=SITE,
        search=False,
        acquisition={"registries": True, "follow_links": False},
    )
    run = drive_clock(workflow.initialize(target))
    assert run["identity"]["selected"]["evidence"] == "supplied website"
    assert "https://en.wikipedia.org/wiki/Example_Power" in run["documents"]


#: A block page served with HTTP 200, as 53.com served this crawler every
#: address on prod pre.18: its reference number and the caller's IP change
#: with every response.
SHELL = (
    "<html><head><title>Error</title><script>var page = 'error';</script></head><body>"
    "<h1>Oops, Something went wrong.</h1><p>The page you’re trying to access doesn’t "
    "appear to exist.</p><p>Reference Number: {ref} IP Address: 10.0.0.{n}</p></body></html>"
)


def shell_every_time():
    served = iter(range(1, 1000))

    def serve(_headers):
        n = next(served)
        return response(SHELL.format(ref=f"{n * 7919:08x}", n=n))

    return serve


def claim(value):
    return {"rank": "normal", "mainsnak": {"datavalue": {"value": value}}}


def test_a_site_whose_home_is_an_error_page_is_refused_and_read_through_its_listed_sites(
    clocked, monkeypatch
):
    """Prod pre.18: 53.com answered every address with one error page and
    HTTP 200, and it was indexed as Fifth Third's home and service pages.
    The item Wikidata holds for the domain lists other official sites on it,
    what the company offers and its industry."""

    timed, pages = clocked
    mortgage = "https://mortgage.example-power.test/"
    pages.update(
        {
            SITE: shell_every_time(),
            mortgage: response(page(body="Home loans and refinancing from Example Power.")),
        }
    )
    item = wikidata("Example Power", article="Example Power")
    item["claims"]["P856"] += [claim(mortgage), claim("https://other.test/")]
    item["claims"]["P1056"] = [claim({"entity-type": "item", "id": "Q1548025"})]
    item["claims"]["P452"] = [claim({"entity-type": "item", "id": "Q837171"})]
    registry_network(
        monkeypatch,
        {
            "Q42": item,
            "Q1548025": {"labels": {"en": {"value": "retail banking"}}},
            "Q837171": {"labels": {"en": {"value": "financial services"}}},
        },
    )
    target = Request(
        company="Example Power", website=SITE, search=False, acquisition={"registries": True}
    )
    run = drive_clock(workflow.initialize(target))

    assert len([address for address, _h, _at in timed if address == SITE]) == 2
    assert run["refused_hosts"] == {"example-power.test": SITE}
    assert run["identity"]["selected"]["evidence"] == "official website on Wikidata"
    assert not any("went wrong" in doc["text"] for doc in run["documents"].values())
    # The listed site on the company's own domain is read; the other domain is not.
    assert "Home loans" in run["documents"][mortgage]["text"]
    assert not any("other.test" in address for address, _h, _at in timed)
    reference = run["documents"]["https://www.wikidata.org/wiki/Q42"]["text"]
    assert "products or services (Wikidata): retail banking" in reference
    assert "industry (Wikidata): financial services" in reference
    assert f"official websites (Wikidata): {SITE}, {mortgage}, https://other.test/" in reference
    records = [row["url"] for row in run["registry"]["records"]]
    assert records.count("https://www.wikidata.org/wiki/Q42") == 1


def test_a_missing_page_served_as_a_page_is_skipped_and_the_site_still_read(clocked):
    timed, pages = clocked
    missing = response(
        "<html><body><h1>Page not found</h1>"
        "<p>Sorry, we could not find that page.</p></body></html>"
    )
    links = "".join(
        f'<a href="{SITE}{path}">{path}</a>' for path in ("about", "contact", "services")
    )
    pages.update(
        {
            SITE: response(page(links)),
            SITE + "about": missing,
            SITE + "contact": missing,
            SITE + "services": response(page(body="We run markets in fifteen states.")),
        }
    )
    run = drive_clock(workflow.initialize(Request(website=SITE, search=False)))

    assert "refused_hosts" not in run and "careful_hosts" not in run
    assert SITE + "about" not in run["documents"] and SITE + "contact" not in run["documents"]
    assert "fifteen states" in run["documents"][SITE + "services"]["text"]
    assert [address for address, _h, _at in timed].count(SITE + "about") == 1


@pytest.mark.parametrize(
    ("address", "content_type", "body", "status"),
    [
        (SITE + "a", "text/html", "<p>Access denied. Reference #18.2f1c</p>", 403),
        (SITE + "a", "text/html", "<p>You have been blocked.</p>", 403),
        (SITE + "a", "text/html", "<h1>Page not found</h1>", 404),
        (SITE, "text/html", "<h1>Page not found</h1>", 403),
        (SITE, "text/html", page(), None),
        (SITE, "application/pdf", "<h1>Page not found</h1>", None),
        (SITE, "text/html", page(body="We kept the grid running; nothing went wrong. " * 40), None),
        (SITE, "text/html", "<script>/* page not found */</script><p>Example Power</p>", None),
    ],
)
def test_an_error_page_stands_for_the_status_it_reports(address, content_type, body, status):
    assert workflow._served_shell({}, address, address, content_type, body) == status


def test_every_request_names_the_crawler_the_robots_rules_address(monkeypatch):
    from pheasant_gtm import robots as policy

    assert policy.AGENT in policy.USER_AGENT
    assert "compatible" in policy.USER_AGENT and "Chrome" not in policy.USER_AGENT
