"""Technology breadth, per-category coverage, and parallel catalog research."""
# ruff: noqa: E402

from __future__ import annotations

import re
import threading
import time

import pytest

pytest.importorskip("pheasant_gtm")

from pheasant_gtm import connector as gtm_connector
from pheasant_gtm import sources, technology, technology_coverage
from pheasant_gtm.evidence import extract
from pheasant_gtm.runtime import IsolationUnavailable
from pheasant_gtm.tech_taxonomy import canonical_category, taxonomy
from pheasant_gtm.technology import (
    TECHNOLOGY_CATEGORY,
    TECHNOLOGY_KIND,
    canonical_name,
    linked_technologies,
    website_markers,
)

SITE = "https://acme.example/"
AS_OF = "2026-12-06"


def _names(text: str, *, kind: str = "jobs") -> set[str]:
    return set(linked_technologies(text, kind=kind, path="/careers", first_party=False))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Experience with Python, R and SQL is required.", {"Python", "R", "SQL"}),
        ("Our R&D team reports quarterly.", set()),
        ("Signed by John R. Smith.", set()),
        ("Acme(R) appliances.", set()),
        ("Proficiency in C/C++ for embedded firmware.", {"C", "C++"}),
        ("See Appendix C for details.", set()),
        ("Experience with SAS programming and Stata.", {"SAS", "Stata"}),
        ("We flew SAS to Copenhagen.", set()),
        ("Analysis in pandas and NumPy with Python.", {"pandas", "NumPy", "Python"}),
        ("Giant pandas live at the zoo.", set()),
        ("We recruit through Greenhouse as our applicant tracking system.", {"Greenhouse"}),
        ("Tomatoes grow in our greenhouse.", set()),
        ("Swift payments settle overnight.", set()),
        ("Build iOS apps in Swift and SwiftUI.", {"Swift"}),
    ],
)
def test_ordinary_words_need_context_to_count_as_technology(text, expected):
    assert _names(text) == expected


def test_requested_categories_are_catalogued_and_addressable():
    examples = {
        "Data & analytics": ["Alteryx", "Informatica", "SQL Server Integration Services"],
        "AI & machine learning": ["Keras", "Azure Machine Learning", "Google Gemini"],
        "Enterprise resource planning (ERP)": ["SYSPRO", "Microsoft Dynamics GP"],
        "Supply chain planning & procurement": ["Coupa", "E2open", "Oracle Demantra"],
        "Databases & search": ["Teradata", "IBM Db2", "SAP HANA"],
        "Programming languages": ["Python", "R", "SQL", "Fortran"],
        "Warehouse management (WMS)": ["Manhattan WMOS", "Fishbowl Inventory"],
        "Scientific & statistical computing": ["MATLAB", "SAS", "Minitab", "Ansys"],
        "Optimization & operations research": ["AMPL", "GAMS", "Hexaly"],
        "Simulation & digital twins": ["AnyLogic", "FlexSim", "NVIDIA Omniverse"],
    }
    for category, names in examples.items():
        for name in names:
            assert TECHNOLOGY_CATEGORY[name] == category, name
    terms = {
        "data": "data-analytics",
        "analytics": "data-analytics",
        "machine learning": "machine-learning",
        "ai": "ai",
        "ERP": "erp",
        "supply chain": "supply-chain",
        "database": "databases-search",
        "web": "public-website",
        "coding languages": "programming-languages",
        "WMS": "wms",
        "scientific": "scientific-computing",
        "optimization": "optimization",
    }
    assert {term: canonical_category(term) for term in terms} == terms
    ids = {concept["id"] for concept in taxonomy()["concepts"]}
    assert set(terms.values()) <= ids


def test_inline_snippets_and_asset_paths_reveal_website_technology():
    page = (
        "<html><head><title>Acme</title>"
        "<script>(function(w,d,s,l,i){j.src='https://www.googletagmanager.com/gtm.js?id='+i;})"
        "(window,document,'script','dataLayer','GTM-X');</script>"
        "<script>!function(f,b,e,v,n,t,s){t.src='https://connect.facebook.net/en_US/fbevents.js'}"
        "();</script>"
        "<script>(function(c,l,a,r,i,t,y){t.src='https://www.clarity.ms/tag/'+i;})();</script>"
        "</head><body><img src='/content/dam/acme/hero.jpg'>"
        "<script src='https://js.hsforms.net/forms/embed/v2.js'></script>"
        "<p>Acme makes pumps.</p></body></html>"
    )
    doc = sources.parse(SITE, "text/html", page, "official")
    assert {
        "Google Tag Manager",
        "Meta Pixel",
        "Microsoft Clarity",
        "Adobe Experience Manager",
        "HubSpot Forms",
    } <= set(doc.web_technologies)
    assert website_markers(["https://cdn.example/app.js"]) == []


def _doc(url: str, kind: str, text: str, **extra) -> sources.Document:
    return sources.Document(
        url,
        "Acme",
        kind,
        text,
        attributed=True,
        content_sha256="sha-" + url.rsplit("/", 1)[-1],
        **extra,
    )


def test_job_posting_platform_is_recorded_as_observed_technology():
    posting = _doc(
        "https://acme.wd5.myworkdayjobs.com/en-US/careers/job/Analyst_R1",
        "jobs",
        "Analyst. Acme is hiring an analyst.",
        ats="Workday",
        job_id="R1",
    )
    found = [item for item in extract(posting, SITE, "Acme", AS_OF) if item["value"]]
    platform = [item for item in found if item["value"] == "Workday Recruiting"]
    assert len(platform) == 1
    assert platform[0]["evidence"]["relation"] == "uses_for_hiring"
    assert platform[0]["evidence"]["content_sha256"] == "sha-Analyst_R1"


def test_every_category_says_named_mentioned_absent_or_unscanned_with_sources():
    pages = [
        _doc(
            SITE + "operations",
            "official",
            "Acme runs SAP S/4HANA for finance. Our planners use optimization models daily.",
        ),
        _doc(
            SITE + "careers/data-engineer",
            "jobs",
            "Data Engineer. Experience with Python and SQL; build data pipelines in our "
            "data warehouse. Familiarity with our warehouse management system is a plus.",
            web_technologies=[],
        ),
        _doc(
            "https://news.example/other",
            "news",
            "Another company deployed machine learning across its plants.",
        ),
    ]
    candidates = [item for doc in pages for item in extract(doc, SITE, "Acme", AS_OF)]
    report = technology_coverage.coverage(pages, candidates, website=SITE, name="Acme", as_of=AS_OF)
    rows = {row["id"]: row for row in report["categories"]}
    assert report["basis"]["official"] == 1 and report["basis"]["jobs"] == 1
    assert rows["erp"]["status"] == "named"
    sap = rows["erp"]["technologies"][0]
    assert sap["name"] == "SAP S/4HANA"
    assert sap["sources"][0] == {
        "url": SITE + "operations",
        "kind": "official",
        "content_sha256": "sha-operations",
        "published": None,
        "relation": sap["sources"][0]["relation"],
    }
    assert rows["programming-languages"]["status"] == "named"
    assert {t["name"] for t in rows["programming-languages"]["technologies"]} == {"Python", "SQL"}
    # Categories named without a product keep the passage and the page's digest.
    assert rows["optimization"]["status"] == "category_only"
    assert rows["optimization"]["mentions"][0]["content_sha256"] == "sha-operations"
    assert rows["wms"]["status"] == "category_only"
    assert rows["data-analytics"]["status"] == "category_only"
    # A third party writing about someone else is not evidence about Acme.
    assert rows["machine-learning"]["status"] == "searched_not_found"
    assert rows["mes"]["status"] == "searched_not_found"
    assert rows["mes"]["searched"] == 3

    # Found on real runs: a director's law degree and a bio's job function.
    bios = [
        _doc(
            SITE + "board",
            "official",
            "Jane Roe holds a JD and an LLM from Georgetown. She led software development.",
        )
    ]
    rows = {
        row["id"]: row["status"]
        for row in technology_coverage.coverage(bios, [], website=SITE, name="Acme", as_of=AS_OF)[
            "categories"
        ]
    }
    assert rows["generative-ai"] == rows["programming-languages"] == "searched_not_found"

    unscanned = technology_coverage.coverage([], [], website=SITE, name="Acme", as_of=AS_OF)
    assert {row["status"] for row in unscanned["categories"]} == {"not_scanned"}


# Each found by indexing 1,000 pages of a company's own site (2026-12-07): depth
# turns every catalogued name that is also an English word into a false positive.
@pytest.mark.parametrize(
    "text",
    [
        "Ali leads the Packer Pantry and Clothing Closet, a student-led group.",
        "Chase's solution: Nix the window completely and turn the box into a belly band.",
        "Steve has been at the helm of our supply chain organization for 32 years.",
        "Garudafood's operations span Java, Sumatra and Sulawesi.",
        "As a sponsor of Monty Python's Spamalot, the brand team was in New York.",
        "The swag includes a limited edition bacon flask and enamel pins.",
        "Stainless steel resists rust and corrosion.",
        "Bridge lances are used for clip attachments, airflow and cable pass-throughs.",
        "Bulky angular designs are a great fit for CNC machining.",
        "DET chose to pursue developing a packer or plug system.",
        # "statistics" satisfies R's own context rule; the ticker is what rules it out.
        "Ryder System, Inc. (NYSE: R) shared fleet statistics with investors.",
        "MISO and the Great Plains states received a DOE grant for transmission.",
        "Regression testing is part of every release.",
        "Windows Server failover clustering keeps the plant online.",
        "As CNN reported last week, the plant expanded.",
        "Projects are tracked with RAG status in the steering committee.",
        "The new transformer at the substation was energized.",
        "The product is ETL listed and UL certified.",
        "IT enrolled every phone in MDM.",
        "Our products meet Codex Alimentarius standards.",
        "Parts printed by SLM and DMLS in titanium.",
        "We are fine-tuning our onboarding process.",
        "Annual performance evals are due in March.",
        "The cursor blinks on the kiosk screen.",
        "We glean insights from customer interviews.",
        "Our dedicated salesforce is working to deliver innovative products.",
        "This confluence of factors changes the reliability risk profile.",
        "Le tableau ci-dessous détaille les considérations les plus importantes.",
        "Il risultato della procedura era anomalo.",
        "The champion trained his protégé for the title fight.",
        "Two SSRs were designated to keep the grid reliable.",
        "She brings experience in enterprise‑scale AI adoption.",
        "We help manufacturers scale AI across every plant.",
    ],
)
def test_ordinary_words_on_deep_pages_are_not_technology(text):
    found = linked_technologies(text, kind="official", path="/news", first_party=True)
    assert set(found) <= {"Windows Server"}, found


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "We built a data mesh with a medallion architecture on our lakehouse, a semantic "
            "layer, and an enterprise ontology behind the knowledge graph.",
            {
                "Data mesh",
                "Medallion architecture",
                "Data lakehouse",
                "Semantic layer",
                "Ontology",
                "Knowledge graph",
            },
        ),
        (
            "Our data governance program covers master data management, data lineage and a "
            "lake database in Azure Synapse.",
            {
                "Data governance",
                "Master data management",
                "Data lineage",
                "Lake database",
                "Azure Synapse Analytics",
            },
        ),
        (
            "Models include gradient boosted decision trees, LSTM networks, logistic "
            "regression, k-means clustering and convolutional neural networks.",
            {
                "Gradient boosting",
                "LSTM",
                "Regression modeling",
                "Clustering",
                "Convolutional neural networks",
            },
        ),
        (
            "Retrieval-augmented generation with hybrid search and reranking, scored by "
            "LLM-as-a-judge evals, on GPT-4o and Claude Sonnet through Amazon Bedrock.",
            {
                "Retrieval-augmented generation",
                "Vector search",
                "Reranking",
                "LLM-as-a-judge",
                "LLM evaluation",
                "OpenAI GPT",
                "Anthropic Claude",
                "Amazon Bedrock",
            },
        ),
        (
            "Agents follow ReAct and plan-and-execute patterns on LangGraph with "
            "human-in-the-loop review, traced in Langfuse.",
            {"ReAct", "Plan-and-execute", "LangGraph", "Human-in-the-loop", "Langfuse"},
        ),
        (
            "Domain-driven design, event sourcing and CQRS across microservices on AWS "
            "Lambda, Azure Functions and Google Cloud Run.",
            {
                "Domain-driven design",
                "Event sourcing",
                "CQRS",
                "Microservices",
                "AWS Lambda",
                "Azure Functions",
                "Google Cloud Run",
            },
        ),
    ],
)
def test_architecture_and_ai_practices_are_traceable(text, expected):
    found = linked_technologies(text, kind="official", path="/engineering", first_party=True)
    assert set(found) == expected
    practices = {name for name, item in found.items() if item["kind"] == "practice"}
    assert practices == {name for name in expected if TECHNOLOGY_KIND[name] == "practice"}


def test_practices_are_reported_beside_products_never_as_them():
    page = _doc(
        SITE + "engineering",
        "official",
        "Our data platform is a medallion architecture lakehouse with a semantic layer. "
        "We evaluate retrieval-augmented generation with LLM-as-a-judge evals.",
    )
    candidates = extract(page, SITE, "Acme", AS_OF)
    kinds = {
        item["value"]: item["evidence"]["kind"]
        for item in candidates
        if item["field"] == "technology_stack"
    }
    assert kinds["Medallion architecture"] == "practice"
    report = technology_coverage.coverage(
        [page], candidates, website=SITE, name="Acme", as_of=AS_OF
    )
    rows = {row["id"]: row for row in report["categories"]}
    assert rows["data-architecture"]["kind"] == "practice"
    assert rows["data-architecture"]["status"] == "named"
    assert rows["genai-techniques"]["status"] == rows["ai-evaluation"]["status"] == "named"
    # A data practice does not make Acme a named user of a data product.
    assert rows["data-analytics"]["status"] != "named"
    assert report["status_counts_by_kind"]["practice"]["named"] == 3
    concepts = {row["id"]: row for row in taxonomy()["concepts"]}
    assert concepts["ml-methods"]["related"] == ["machine-learning", "scientific-computing"]


def test_spellings_that_differ_only_in_case_name_different_things():
    assert canonical_name("React") == "React"
    assert canonical_name("ReAct") == "ReAct"
    assert canonical_name("react") == "React"
    assert TECHNOLOGY_KIND["React"] == "product" and TECHNOLOGY_KIND["ReAct"] == "practice"


def test_indexed_matching_finds_what_one_alternation_of_every_alias_finds():
    # The index replaced a single alternation over ~2,000 aliases that cost
    # ~0.2 ms per character; it must stay the same answer.
    def pattern(index, alias):
        body = re.escape(alias)
        if alias not in technology._CASE_SENSITIVE:
            body = f"(?i:{body})"
        edge = technology.JOINERS
        return rf"(?<![{edge}])(?P<p{index}>{body})(?![{edge}])"

    every = re.compile("|".join(pattern(i, a) for i, (a, _) in enumerate(technology._ALIASES)))
    texts = [
        "Experience with C#, .NET, ASP.NET Core, C++ and x.NET; SAP S/4HANA and SAP.",
        "React apps, ReAct agents, k-means, A/B testing, 6 River Systems, IBM i on AS/400.",
        "Gemini 2.5 Pro, GPT-4o mini, Llama 3.1 and Mistral 7B on Azure AI Foundry.",
        "Medallion architecture (bronze/silver/gold) in Azure Databricks with Unity Catalog.",
        "Ryder (NYSE: R) uses R and SAS; Körber and Dassault Systèmes 3DEXPERIENCE.",
        "Autodesk Inventor, Adobe Illustrator, PTC Creo Elements/Pro and microsoft visio.",
        "Boomi AtomSphere, Dell Boomi, MuleSoft Anypoint Platform and Infios WMS-ready.",
    ]
    for text in texts:
        expected = [(m.start(), m.end(), int(m.lastgroup[1:])) for m in every.finditer(text)]
        assert technology._alias_matches(text) == expected, text
    # A selection is the same alternation over the selected aliases only.
    kept = frozenset(i for i, (_, name) in enumerate(technology._ALIASES) if name != "Boomi")
    narrowed = re.compile(
        "|".join(pattern(i, a) for i, (a, _) in enumerate(technology._ALIASES) if i in kept)
    )
    for text in texts:
        expected = [(m.start(), m.end(), int(m.lastgroup[1:])) for m in narrowed.finditer(text)]
        assert technology._alias_matches(text, kept) == expected, text


@pytest.mark.parametrize(
    ("text", "expected", "family"),
    [
        ("We built the pipeline in Alteryx Designer.", "Alteryx", "Data & analytics"),
        ("Workflows run on Alteryx Analytics Cloud.", "Alteryx", "Data & analytics"),
        ("Integrations use Dell Boomi.", "Boomi", "Integration platforms (iPaaS)"),
        ("Experience with Boomi AtomSphere required.", "Boomi", "Integration platforms (iPaaS)"),
        ("Our warehouses run Infios WMS.", "Infios", "Warehouse management (WMS)"),
        ("We migrated to the Infios warehouse platform.", "Infios", "Warehouse management (WMS)"),
        ("APIs are published through MuleSoft Anypoint Platform.", "MuleSoft", None),
        ("EDI flows through SnapLogic and webMethods.", "SnapLogic", None),
    ],
)
def test_named_integration_and_warehouse_products_match_each_spelling(text, expected, family):
    found = linked_technologies(text, kind="jobs", path="/careers", first_party=False)
    assert expected in found, text
    assert found[expected]["tier"] == "core"
    if family:
        assert found[expected]["category"] == family


def test_extended_tier_is_attributed_and_matched_as_written():
    source = technology.EXTENDED_CATALOG["source"]
    assert source["license"] == "CC BY 4.0"
    assert "O*NET 31.0 Database" in source["attribution"]
    assert "USDOL/ETA" in source["attribution"] and source["changes"]
    tiers = set(technology.TECHNOLOGY_TIER.values())
    assert tiers == {"core", "extended"}
    assert sum(1 for tier in technology.TECHNOLOGY_TIER.values() if tier == "extended") > 4000
    found = _names("Experience with Autodesk Inventor and Adobe Illustrator is required.")
    assert {"Autodesk Inventor", "Adobe Illustrator"} <= found
    assert technology.TECHNOLOGY_TIER["Autodesk Inventor"] == "extended"
    # Extended spellings are case-sensitive, and a one-word extended name needs
    # software context; a word for a kind of software is not a product at all.
    assert technology.TECHNOLOGY_TIER["Clarizen"] == "extended"
    assert "Clarizen" not in _names("Clarizen was founded by two friends.", kind="official")
    assert "Clarizen" not in _names("clarizen software", kind="official")
    assert "Clarizen" in _names("Projects are tracked in Clarizen software.")
    for word in ("Concurrency", "Middleware", "Stormwater", "Debuggers", "Telephony", "Wiki"):
        assert word not in technology.TECHNOLOGY_CATEGORY

    # The tiers never share a spelling: the curated entry owns it, so a rebuild
    # is owed whenever the core catalog gains a name.
    def spellings(tier):
        return {
            spelling.casefold()
            for name, owner in technology.TECHNOLOGY_TIER.items()
            if owner == tier
            for spelling in (name, *technology.SPELLINGS[name])
        }

    assert not spellings("core") & spellings("extended")
    # Social networks are where a company markets, not what it runs.
    for name in ("LinkedIn", "Facebook", "Instagram", "TikTok", "YouTube"):
        assert name not in technology.TECHNOLOGY_CATEGORY


def test_selection_narrows_families_and_names_and_refuses_unknowns():
    from pheasant_gtm.catalog import Request, TechnologySelection
    from pheasant_gtm.technology_selection import listing, resolve

    assert resolve(None) is technology.ALL
    assert resolve(TechnologySelection()) is technology.ALL
    text = "Our stack: SAP S/4HANA, Infios WMS, Boomi, Python and Alteryx."
    scope = resolve(TechnologySelection(families=["WMS", "ipaas"], include=["Alteryx"]))
    found = linked_technologies(text, kind="jobs", path="/careers", first_party=False, scope=scope)
    assert set(found) == {"Infios", "Boomi", "Alteryx"}
    scope = resolve(TechnologySelection(exclude_families=["erp"], exclude=["Python"]))
    found = linked_technologies(text, kind="jobs", path="/careers", first_party=False, scope=scope)
    assert "SAP S/4HANA" not in found and "Python" not in found and "Boomi" in found
    core = resolve(TechnologySelection(tiers=["core"]))
    assert core.admits("Boomi") and not core.admits("Autodesk Inventor")
    products = resolve(TechnologySelection(kinds=["product"]))
    assert products.admits("Python") and not products.admits("Data mesh")
    # A deselected longer spelling does not hide a selected shorter one.
    narrow = resolve(TechnologySelection(exclude=["Azure Machine Learning"]))
    found = linked_technologies(
        "Models train in Azure Machine Learning.",
        kind="jobs",
        path="/careers",
        first_party=False,
        scope=narrow,
    )
    assert "Azure Machine Learning" not in found and "Azure" in found
    assert (
        resolve(TechnologySelection(families=["wms"])).digest
        == resolve(TechnologySelection(families=["Warehouse management (WMS)"])).digest
    )
    for bad in ({"families": ["not a family"]}, {"include": ["Not A Product 9000"]}):
        with pytest.raises(ValueError, match="Unknown technology"):
            Request(company="Acme", technologies=bad)
    with pytest.raises(ValueError, match="leaves nothing"):
        Request(company="Acme", technologies={"families": ["wms"], "kinds": ["practice"]})
    catalog = listing()
    assert catalog["totals"]["extended"] > 4000
    assert {row["id"] for row in catalog["families"]} >= {"integration-platforms", "wms"}
    page = listing(family="integration-platforms", query="boomi")
    assert [row["name"] for row in page["technologies"]] == ["Boomi"]
    assert "Dell Boomi" in page["technologies"][0]["aliases"]


def test_unselected_categories_are_not_reported_as_searched():
    from pheasant_gtm.catalog import TechnologySelection
    from pheasant_gtm.technology_selection import resolve

    pages = [_doc(SITE + "ops", "official", "Acme runs SAP S/4HANA and Infios WMS.")]
    scope = resolve(TechnologySelection(families=["wms"]))
    candidates = [item for doc in pages for item in extract(doc, SITE, "Acme", AS_OF, scope=scope)]
    assert {item["value"] for item in candidates if item["field"] == "technology_stack"} == {
        "Infios"
    }
    report = technology_coverage.coverage(
        pages, candidates, website=SITE, name="Acme", as_of=AS_OF, scope=scope
    )
    rows = {row["id"]: row for row in report["categories"]}
    assert rows["wms"]["status"] == "named"
    assert rows["erp"]["status"] == "not_selected" and rows["erp"]["technologies"] == []
    assert report["selection"] == scope.digest
    assert report["status_counts"]["not_selected"] > 40


def test_catalog_researches_companies_in_parallel_and_reports_in_due_order(monkeypatch):
    due = [{"company_id": f"c{index}", "settings_json": "{}"} for index in range(6)]
    active, peak, lock = [0], [0], threading.Lock()

    def research(self, row, index, total):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.05)
        with lock:
            active[0] -= 1
        return "blocked" if row["company_id"] in {"c4", "c1"} else None

    store = gtm_connector.gtm_catalog
    monkeypatch.setattr(store, "outdated_reports", lambda *a, **k: [])
    monkeypatch.setattr(store, "describe_pending", lambda *a, **k: [])
    monkeypatch.setattr(store, "due", lambda *a, **k: due)
    monkeypatch.setattr(store, "archive_inventory", lambda *a, **k: {})
    monkeypatch.setattr(store, "listings", lambda *a, **k: [])
    monkeypatch.setattr(gtm_connector.observations, "history", lambda *a, **k: {})
    monkeypatch.setattr(gtm_connector.GTMConnector, "_research_company", research)
    monkeypatch.setenv(gtm_connector.CATALOG_WORKERS, "3")

    connector = object.__new__(gtm_connector.GTMConnector)
    connector.source = type("Source", (), {"name": "catalog"})()
    connector.sync_mode = "incremental"
    connector.state = None
    connector.listing_progress = None
    assert connector._catalog_items() == []
    assert peak[0] == 3
    details = connector.listing_details["gtm_catalog"]
    assert details["attempted"] == 6
    assert details["failed_company_ids"] == ["c1", "c4"]

    def unavailable(self, row, index, total):
        raise gtm_connector.ConnectorUnavailable("sandbox") from IsolationUnavailable("no")

    monkeypatch.setattr(gtm_connector.GTMConnector, "_research_company", unavailable)
    with pytest.raises(gtm_connector.ConnectorUnavailable):
        connector._catalog_items()
