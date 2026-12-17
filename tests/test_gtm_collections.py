"""Managed GTM sources follow the same indexing and retrieval contracts as other sources."""
# ruff: noqa: E402

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

import pytest

pytest.importorskip("pheasant_gtm")

from fastapi.testclient import TestClient
from pheasant_gtm import collection_service as gtm_collections
from pheasant_gtm import connector as gtm_connector
from pheasant_gtm import runtime, web_archive, worker
from pheasant_gtm.sources import FetchError

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.graph.sql import SqlGraph
from pheasant.graph.traversal import neighbors as graph_neighbors
from pheasant.mcp_server.tools import PheasantTools
from pheasant.registry.source_registry import SourceRegistry
from pheasant.sync.connectors import ConnectorUnavailable

SITE = "https://acme.example/"
NEWS = SITE + "news/modernization"
ABOUT = "Acme develops analytics for warehouse operations."
SOURCE = "acme-context"
SEED_SOURCE = "acme-input"


def test_catalog_indexes_company_folders_and_queries_published_provenance(
    monkeypatch, loaded_config
):
    # The test drives sync directly. The API scheduler would start a second writer.
    monkeypatch.setattr(loaded_config.sync.scheduler, "enabled", False)
    monkeypatch.setattr(loaded_config.sync.scheduler, "startup_sync", False)
    parser_calls(monkeypatch)
    today = datetime.now(UTC).date().isoformat()
    bravo_primary = "https://bravo.example/"
    bravo_fallback = "https://investors.bravo.example/"
    calls = []
    research_updates = []
    list_items = gtm_connector.GTMConnector.list_items

    def track_catalog_progress(connector):
        if connector.catalog:
            connector.listing_progress = lambda *args: research_updates.append(args)
        return list_items(connector)

    def fetch(target, _robots, **_options):
        calls.append(target)
        if target == bravo_primary:
            raise FetchError("network read failed", retryable=True)
        if target == NEWS:
            body = (
                '<title>Acme modernization</title><script type="application/ld+json">'
                f'{{"@type":"NewsArticle","datePublished":"{today}"}}'
                "</script><p>We are implementing a cloud migration using Azure.</p>"
                "<p>Publisher-only sentence.</p>"
            )
            return target, "text/html", body
        company = "Acme" if target == SITE else "Bravo"
        return (
            target,
            "text/html",
            (
                f"<title>{company}</title><p>{company} provides analytics.</p>"
                '<script src="https://www.googletagmanager.com/gtm.js?id=example"></script>'
                "<p>We run PostgreSQL and Kubernetes in production.</p>"
                + (
                    "<p>We use Infor WMS, SAP ECC, UiPath and IBM ILOG CPLEX.</p>"
                    if company == "Bravo"
                    else f'<meta name="description" content="{ABOUT}">'
                    "<p>We run PyTorch and MLflow in production.</p>"
                )
            ),
        )

    monkeypatch.setattr(gtm_connector, "fetch", fetch)
    monkeypatch.setattr(gtm_connector.GTMConnector, "list_items", track_catalog_progress)
    tools = PheasantTools(loaded_config)
    registry = SourceRegistry(loaded_config, tools.state)
    app = create_app(loaded_config)
    source = "company-research"
    prefix = f"/gtm/catalogs/{source}"
    definition = {"key": "support_tier", "definition": "The verified customer support tier."}
    with TestClient(app, base_url="http://localhost:8765") as client:

        def register(company, website, urls, fields, segment=None, fallbacks=(), naics_code=None):
            reply = client.post(
                "/gtm/collections",
                json={
                    "name": source,
                    "company_id": company.lower(),
                    "segment": segment,
                    "sync_now": False,
                    "target": {
                        "company": company,
                        "naics_code": naics_code,
                        "website": website,
                        "urls": urls,
                        "fields": fields,
                        "search": False,
                        "acquisition": {
                            "follow_links": False,
                            "identity_fallback_urls": list(fallbacks),
                            "max_attempts": 1,
                        },
                    },
                },
            )
            assert reply.status_code == 200, reply.text
            return reply.json()

        assert (
            register("Acme", SITE, [NEWS], [definition], "technology", naics_code="513210")["path"]
            == "acme/company-context.md"
        )
        register("Bravo", bravo_primary, [], [], fallbacks=[bravo_fallback])
        assert sum(row["name"] == source for row in registry.list_sources()) == 1
        assert client.post(prefix + "/query", json={}).json()["companies"] == []
        registry.adopt(source)
        assert tools.engine.sync_source(source, "incremental").indexed_artifacts == 7
        completed = client.get(f"/sources/{source}/wait", params={"timeout_seconds": 0}).json()
        assert completed["state"] == "finished"
        assert set(completed["last_sync"]["gtm_catalog"]["attempted_company_ids"]) == {
            "acme",
            "bravo",
        }
        repeated = register("Acme", SITE, [NEWS], [definition], "technology", naics_code="513210")
        assert repeated["company_pending"] is False
        concepts = client.get("/gtm/technology-taxonomy").json()["concepts"]
        assert any(item["id"] == "optimization" for item in concepts)
        skos = client.get("/gtm/technology-taxonomy", params={"format": "skos"})
        assert skos.headers["content-type"].startswith("application/ld+json")
        assert skos.json()["@graph"][0]["@type"] == "skos:ConceptScheme"
        found = client.get("/gtm/technologies", params={"family": "ipaas", "query": "boomi"})
        assert [row["name"] for row in found.json()["technologies"]] == ["Boomi"]
        assert client.get("/gtm/technologies").json()["totals"]["extended"] > 4000
        assert client.get("/gtm/technologies", params={"family": "nope"}).status_code == 400
        assert ("researching", 0, 2, "acme · 1 page attempt saved") in research_updates
        assert ("researching", 1, 2, "bravo · 1 page attempt saved") in research_updates
        listing = client.post(prefix + "/query", json={"limit": 1}).json()
        assert [row["company_id"] for row in listing["companies"]] == ["acme"]
        assert listing["has_more"]
        page_two = client.post(prefix + "/query", json={"offset": 1}).json()
        assert [row["company_id"] for row in page_two["companies"]] == ["bravo"]
        # Search is case-insensitive and treats wildcard characters literally.
        for term in ("ACM", "ACME.EXAMPLE", "brAvO"):
            matches = client.post(prefix + "/query", json={"search": term}).json()
            assert [row["company_id"] for row in matches["companies"]] == [
                "bravo" if term == "brAvO" else "acme"
            ]
        assert client.post(prefix + "/query", json={"search": "%"}).json()["companies"] == []
        for sort in ("company", "domain"):
            listing = client.post(
                prefix + "/query",
                json={
                    "sort": sort,
                    "descending": True,
                    "limit": 1,
                },
            ).json()
            assert [row["company_id"] for row in listing["companies"]] == ["bravo"]
            assert listing["has_more"]
            page = client.post(
                prefix + "/query",
                json={
                    "sort": sort,
                    "descending": True,
                    "offset": 1,
                },
            ).json()
            assert [row["company_id"] for row in page["companies"]] == ["acme"]
        assert client.post(prefix + "/query", json={"sort": "invalid"}).status_code == 422
        bravo = client.get(prefix + "/companies/bravo").json()
        assert bravo["identity_method"] == "official_fallback"
        assert bravo["domain"] == "investors.bravo.example"
        assert "operator-supplied official fallback" in bravo["markdown"]
        for technology in (
            "Infor Warehouse Management",
            "WMS",
            "warehouse management (wms)",
            "ERP",
            "Automation",
            "optimization",
        ):
            response = client.post(prefix + "/query", json={"technology": technology})
            assert response.status_code == 200, response.text
            assert [item["company_id"] for item in response.json()["companies"]] == ["bravo"]
        assert client.post(prefix + "/query", json={"technology": "TMS"}).json()["companies"] == []
        for technology in ("AI", "machine-learning", "MLOps"):
            response = client.post(prefix + "/query", json={"technology": technology})
            assert [item["company_id"] for item in response.json()["companies"]] == ["acme"]
        assert "Infor WMS" not in bravo["fields"]["web_technologies"]["value"]
        matches = client.post(
            prefix + "/query", json={"field": "technology_stack", "value": "Azure"}
        )
        assert matches.status_code == 200, matches.text
        assert [row["company_id"] for row in matches.json()["companies"]] == ["acme"]
        lead_matches = client.post(
            prefix + "/query",
            json={"industry_code": "51", "naics_code": "513210", "technology": "Microsoft Azure"},
        )
        assert lead_matches.status_code == 200, lead_matches.text
        (company_row,) = lead_matches.json()["companies"]
        assert company_row["classification"]["sub_industry"] == "Software Publishers"
        in_segment = client.post(
            prefix + "/query", json={"segment": "technology", "field": "domain"}
        )
        assert in_segment.status_code == 200, in_segment.text
        assert [(row["company_id"], row["segment"]) for row in in_segment.json()["companies"]] == [
            ("acme", "technology")
        ]
        tree = client.get("/documents/tree", params={"source_name": source}).json()
        assert "acme" in json.dumps(tree) and "bravo" in json.dumps(tree)
        acme = client.get(prefix + "/companies/acme").json()
        assert acme["segment"] == "technology"
        assert (
            acme["fields"]["support_tier"]["definition"]["definition"] == definition["definition"]
        )
        assert set(acme["fields"]["technology_stack"]["value"]) == {
            "Azure",
            "PostgreSQL",
            "Kubernetes",
            "PyTorch",
            "MLflow",
        }
        assert "## Technology categories" in acme["markdown"]
        assert "- Machine learning" in acme["markdown"]
        # The page a person reads names no evidence digest; its references
        # are in company-sources.md beside it, linked to the saved pages.
        assert "Source reference" not in acme["markdown"]
        assert not re.search(r"[0-9a-f]{24}", acme["markdown"].split("<!--")[0])
        assert "[company-sources.md](company-sources.md)" in acme["markdown"]
        cited = client.get(
            "/documents/content",
            params={"source_name": source, "path": "acme/company-sources.md"},
        ).json()["content"]
        assert "# GTM company sources" in cited
        page_file = f"news-modernization-{web_archive.reference(NEWS)}.txt"
        assert f"[{page_file}](pages/{page_file})" in cited
        assert acme["classification"]["source"] == "operator"
        assert acme["fields"]["naics_code"]["value"] == "513210"
        technologies = {row["name"]: row for row in acme["technology"]}
        assert technologies["PostgreSQL"]["signals"][0]["relationship"] == "internal_use"
        assert technologies["PostgreSQL"]["signals"][0]["relation"] == "uses"
        assert technologies["Azure"]["signals"][0]["relationship"] == "change_in_progress"
        assert technologies["Azure"]["signals"][0]["relation"] == "evaluating_or_migrating"
        assert technologies["Google Tag Manager"]["signals"][0]["relationship"] == "public_website"
        assert {row["property"] for row in acme["hubspot"]} >= {
            "Industry",
            "Industry group",
            "Web Technologies",
        }
        assert "Publisher-only" not in json.dumps(acme)
        detail = client.get(prefix + "/companies/acme", params={"field": "technology_stack"}).json()
        assert list(detail["fields"]) == ["technology_stack"]
        assert detail["evidence"] and set(detail["evidence"][0]["field_keys"]) >= {
            "technology_stack"
        }
        ref = next(item["graph_node_id"] for item in detail["evidence"] if item["kind"] == "news")
        graph = tools.engine.graph_builder.graph
        edges = graph.get_edge_data(acme["artifact_id"], ref)
        assert any(edge["type"] == "derived_from" for edge in edges.values())
        page_path = f"acme/pages/news-modernization-{web_archive.reference(NEWS)}.txt"
        params = {"source_name": source, "path": page_path}
        document = client.get("/documents/content", params=params).json()
        assert document["page"] == {"url": NEWS, "available": True}
        assert "Publisher-only sentence." in document["content"]
        assert "<script" not in document["content"]
        html = client.get("/documents/page", params=params)
        assert html.status_code == 200
        assert "sandbox" in html.headers["content-security-policy"] and "<script" in html.text
        page_id = document["document"]["id"]
        link = next(
            edge
            for edge in graph.get_edge_data(acme["artifact_id"], page_id).values()
            if edge.get("extension_input")
        )
        assert link["type"] == "derived_from" and "technology_stack" in link["field_keys"]
        chunk_ids = {
            target
            for _, target, edges in graph.out_edges(page_id)
            if any(edge["type"] == "has_chunk" for edge in edges.values())
        }
        assert chunk_ids
        downloaded = client.get(prefix + "/companies/acme/evidence")
        assert "attachment" in downloaded.headers["content-disposition"]
        assert NEWS in downloaded.json()["source_links"].values()
        assert acme["fields"]["about"]["status"] == "observed"
        assert acme["fields"]["about"]["value"] == "Acme provides analytics."
        assert not acme["fields"]["about"]["withheld"]
        assert acme["fields"]["about"]["detail"]["statements"][0]["evidence_ids"]
        assert ABOUT not in json.dumps(acme)
        about_response = client.get(
            prefix + "/companies/acme/evidence",
            params={"field": "about", "revision": acme["revision"]},
        )
        assert about_response.status_code == 200, about_response.text
        assert about_response.headers["cache-control"] == "no-store"
        about = about_response.json()
        assert list(about["source_links"].values()) == [SITE]
        assert about["research"]["value"] == ABOUT and about["research"]["method"] == "metadata"
        assert about["research"]["evidence"][0]["quote"] == ABOUT
        assert about["research"]["evidence"][0]["url"] == SITE
        missing = client.get(prefix + "/companies/acme/evidence", params={"field": "description"})
        assert (
            missing.json()["research"]["reason"] == "No attributable evidence met the field policy"
        )
        assert (
            client.get(
                prefix + "/companies/acme/evidence", params={"field": "about", "revision": "stale"}
            ).status_code
            == 422
        )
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
                    "clientInfo": {"name": "gtm-catalog-test", "version": "1"},
                },
            },
        )
        assert hello.status_code == 200, hello.text
        mcp = client.post(
            "/mcp/",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "get_gtm_company",
                    "arguments": {
                        "knowledge_base": loaded_config.knowledge_base_id,
                        "source_name": source,
                        "company_id": "acme",
                        "field": "technology_stack",
                    },
                },
            },
        )
        assert mcp.status_code == 200, mcp.text
        result = mcp.json()["result"]
        assert not result.get("isError") and "Azure" in json.dumps(result)
        tools.engine.sync_source(source, "full")
        assert client.get(prefix + "/companies/acme").json()["revision"] == acme["revision"]
        previous_fetch_count = len(calls)
        assert tools.engine.sync_source(source, "incremental").indexed_artifacts == 0
        assert len(calls) == previous_fetch_count
        neighbors = graph_neighbors(
            SqlGraph(tools.state, loaded_config.knowledge_base_id),
            acme["artifact_id"],
            2,
            ["derived_from", "has_chunk"],
        )
        assert page_id in json.dumps(neighbors)
        assert any(chunk_id in json.dumps(neighbors) for chunk_id in chunk_ids)

        register(
            "Acme", SITE, [], [definition | {"definition": "The published customer support tier."}]
        )
        assert client.get(prefix + "/companies/acme").json()["revision"] == acme["revision"]
        # The curated document, and the dropped news page's last version kept
        # under acme/history/ as point-in-time evidence.
        assert tools.engine.sync_source(source, "incremental").indexed_artifacts == 3
        history = json.dumps(
            tools.search_context(
                loaded_config.knowledge_base_id, "cloud migration Azure", source_name=source
            )
        )
        assert "acme/history/" in history
        current = client.get(prefix + "/companies/acme").json()
        assert (
            current["artifact_id"] == acme["artifact_id"]
            and current["revision"] != acme["revision"]
        )
        assert "segment" not in current
        assert ref not in graph
        assert client.get("/documents/page", params=params).status_code == 404
        assert page_id not in graph
        assert (
            client.post(
                prefix + "/query", json={"field": "technology_stack", "value": "Azure"}
            ).json()["companies"]
            == []
        )
        from pheasant_gtm import catalog_store as gtm_catalog

        assert gtm_catalog.request_refresh(
            tools.state, source, "bravo", deep=True, page_limit=250, excerpt_limit=250
        )
        previous = client.get(prefix + "/companies/bravo").json()
        assert previous["revision"] == bravo["revision"] and previous["publication_pending"]
        assert tools.engine.sync_source(source, "incremental").indexed_artifacts == 1
        deep = client.get(prefix + "/companies/bravo").json()
        assert not deep["publication_pending"]
        assert deep["research"]["documents"] == 1
        assert deep["research"]["page_limit"] == deep["research"]["excerpt_limit"] == 250
        assert 0 < deep["research"]["excerpts"] <= 250
        assert deep["research"]["fields_searched"] > 0
        inventory = client.get(prefix + "/companies/bravo/research-documents")
        assert inventory.status_code == 200 and inventory.headers["cache-control"] == "no-store"
        assert inventory.json()["passage_count"] == deep["research"]["passages"]
        assert (
            len(inventory.json()["documents"])
            == deep["research"]["documents"]
            == sum(deep["research"]["documents_by_kind"].values())
        )
        assert [item["url"] for item in inventory.json()["documents"]] == [bravo_fallback]
        assert set(inventory.json()["documents"][0]) == {"url", "title", "kind", "published"}
        assert "We use Infor WMS" not in json.dumps(deep)
        response = client.get(
            prefix + "/companies/bravo/evidence",
            params={"field": "technology_stack", "revision": deep["revision"]},
        )
        assert response.status_code == 200, response.text
        assert response.json()["research"]["items"]
        before = calls.copy()
        assert gtm_catalog.request_refresh(tools.state, source, "bravo", excerpt_limit=1, deep=True)
        assert tools.engine.sync_source(source, "incremental").indexed_artifacts == 1
        assert calls == before
        narrowed = client.get(prefix + "/companies/bravo").json()
        assert narrowed["research"]["excerpt_limit"] == narrowed["research"]["excerpts"] == 1
        assert tools.engine.sync_source(source, "incremental").indexed_artifacts == 0

        company_url = prefix + "/companies/acme"
        assert client.delete(company_url).json()["status"] == "removed"
        assert client.delete(company_url).json()["status"] == "removed"
        assert client.get(company_url).status_code == 404
        tools.engine.sync_source(source, "incremental")
        assert not tools.state.rows(
            "SELECT 1 FROM artifacts WHERE source_id=? AND relative_path LIKE 'acme/%'", (source,)
        )
        assert gtm_catalog.publication(tools.state, source, "acme", current["revision"])


def parser_calls(monkeypatch):
    calls = []

    def parse(operation, payload):
        calls.append((operation, payload.get("target")))
        return worker._dispatch({"operation": operation, **payload})

    monkeypatch.setattr(runtime, "_parse", parse)
    return calls


def test_collection_is_a_resyncable_search_source(monkeypatch, loaded_config):
    technology = "Azure"
    outage = False
    fetched = []
    parsed = parser_calls(monkeypatch)
    today = datetime.now(UTC).date().isoformat()

    def fetch(target, _robots, **_options):
        fetched.append(target)
        if target == SITE:
            body = (
                '<title>Acme</title><script type="application/ld+json">'
                '{"@type":"Organization","name":"Acme","url":"https://acme.example/"}'
                "</script><p>Publisher-only sentence.</p>"
            )
            return SITE, "text/html", body
        if target == NEWS:
            if outage:
                raise FetchError("HTTP 503", retryable=True)
            body = (
                '<title>Acme news</title><script type="application/ld+json">'
                f'{{"@type":"NewsArticle","datePublished":"{today}"}}'
                f"</script><p>We are implementing a cloud migration using {technology}.</p>"
            )
            return NEWS, "text/html", body
        return target, "application/xml", "<urlset/>"

    monkeypatch.setattr(gtm_connector, "fetch", fetch)
    tools = PheasantTools(loaded_config)
    kb = loaded_config.knowledge_base_id
    registry = SourceRegistry(loaded_config, tools.state)
    registry.install(
        {
            "name": SEED_SOURCE,
            "type": "web_collection",
            "path": "/unused",
            "urls": [NEWS],
        }
    )
    app = create_app(loaded_config)
    with TestClient(app) as client:
        assert {"id": "gtm", "ui_routes": ["/gtm"]} in client.get("/extensions").json()[
            "extensions"
        ]
        created = client.post(
            "/gtm/collections",
            json={
                "name": SOURCE,
                "target": {"company": "Acme", "website": SITE, "search": False},
                "input_source": SEED_SOURCE,
                "sync_now": False,
            },
        )
        assert created.status_code == 200, created.text
        assert created.json()["source"]["type"] == "gtm_research"
    registry.adopt(SOURCE)
    progress = []
    first_sync = tools.engine.sync_source(
        SOURCE, "incremental", on_progress=lambda *event: progress.append(event)
    )
    assert first_sync.indexed_artifacts == 4
    assert any(event[0] == "researching" and event[1] > 0 for event in progress)
    first = gtm_collections.describe(tools.services, SOURCE)
    assert first["indexed_revision"] == first["curated_revision"]
    result = tools.search_context(kb, "Azure", source_name=SOURCE, mode="text")
    assert "company-context.md" in json.dumps(result)
    publisher = tools.search_context(kb, "Publisher-only sentence", source_name=SOURCE, mode="text")
    assert "pages/home-" in json.dumps(publisher)
    initial_parses = len(parsed)
    assert tools.engine.sync_source(SOURCE, "incremental").indexed_artifacts == 0
    assert len(parsed) == initial_parses
    assert fetched.count(NEWS) == 2

    outage = True
    with pytest.raises(ConnectorUnavailable, match="unresolved transient"):
        tools.engine.sync_source(SOURCE, "incremental")
    assert (
        gtm_collections.describe(tools.services, SOURCE)["indexed_revision"]
        == first["indexed_revision"]
    )
    outage = False
    technology = "Terraform"
    # The curated document, the changed page, and the Azure version kept as
    # point-in-time history.
    assert tools.engine.sync_source(SOURCE, "incremental").indexed_artifacts == 4
    changed = gtm_collections.describe(tools.services, SOURCE)
    assert changed["indexed_revision"] != first["indexed_revision"]
    current = tools.search_context(kb, "Terraform", source_name=SOURCE, mode="text")
    assert "company-context.md" in json.dumps(current)
    assert "Azure" not in json.dumps(current)
    history = tools.search_context(kb, "Azure cloud migration", source_name=SOURCE, mode="text")
    assert "history/" in json.dumps(history)

    registry.install(
        {
            "name": SEED_SOURCE,
            "type": "web_collection",
            "path": "/unused",
            "urls": [],
        }
    )
    # The curated document changes and the Terraform page moves to history.
    assert tools.engine.sync_source(SOURCE, "incremental").indexed_artifacts == 3
    removed = tools.search_context(kb, "Terraform", source_name=SOURCE, mode="text")
    assert "company-context.md" not in json.dumps(removed)
    assert "history/" in json.dumps(removed)
    assert tools.engine.sync_source(SOURCE, "incremental").indexed_artifacts == 0


def test_mcp_registers_the_same_source(loaded_config):
    kb = loaded_config.knowledge_base_id
    headers = {"accept": "application/json, text/event-stream"}
    app = create_app(loaded_config)
    with TestClient(app, base_url="http://localhost:8765") as client:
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
                    "clientInfo": {"name": "gtm-test", "version": "1"},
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
                    "name": "register_gtm_collection",
                    "arguments": {
                        "knowledge_base": kb,
                        "request": {
                            "name": SOURCE,
                            "target": {
                                "website": SITE,
                                "search": False,
                                "fields": [
                                    {"key": "fleet", "definition": "Disclosed operating fleet."}
                                ],
                                "playbook": {
                                    "name": "Transport research",
                                    "slots": [{"slot": "scale", "terms": ["fleet", "aircraft"]}],
                                },
                                "seller_profile": {
                                    "name": "Transport seller",
                                    "offering": "Fleet scheduling",
                                    "criteria": [
                                        {
                                            "name": "Scheduling need",
                                            "terms": ["scheduling"],
                                            "question": "How is the fleet scheduled?",
                                        }
                                    ],
                                },
                                "watch_list": [{"name": "Operations Workbench"}],
                            },
                            "sync_now": False,
                        },
                    },
                },
            },
        )
        assert reply.status_code == 200, reply.text
        result = reply.json()["result"]
        assert not result.get("isError"), result
        status = client.get(f"/gtm/collections/{SOURCE}")
        assert status.status_code == 200, status.text
        assert status.json()["source_type"] == "gtm_research"
        assert status.json()["indexed_revision"] is None


def test_managed_source_rejects_model_review(loaded_config: PheasantConfig):
    with TestClient(create_app(loaded_config)) as client:
        response = client.post(
            "/gtm/collections",
            json={
                "name": SOURCE,
                "target": {"website": SITE, "review": True},
                "sync_now": False,
            },
        )
    assert response.status_code == 422


def test_deleted_posting_stays_as_dated_point_in_time_evidence(monkeypatch, loaded_config):
    from pheasant_gtm import observations

    job = SITE + "careers/jobs/4242"
    state = {"posting": "live"}
    parser_calls(monkeypatch)

    def fetch(target, _robots, **_options):
        if target == SITE:
            body = (
                '<title>Acme</title><script type="application/ld+json">'
                '{"@type":"Organization","name":"Acme","url":"https://acme.example/"}'
                "</script><p>Acme home.</p>"
            )
            return SITE, "text/html", body
        if target == job:
            if state["posting"] == "deleted":
                raise FetchError("HTTP 404", status=404)
            posting = {
                "@context": "https://schema.org",
                "@type": "JobPosting",
                "title": "Platform engineer",
                "datePosted": datetime.now(UTC).date().isoformat(),
                "identifier": {"@type": "PropertyValue", "value": "4242"},
                "hiringOrganization": {"@type": "Organization", "name": "Acme", "sameAs": SITE},
                "description": "The platform team hires an engineer to run Kubernetes "
                "clusters for warehouse robotics.",
            }
            return (
                job,
                "text/html",
                f'<title>Platform engineer</title><script type="application/ld+json">'
                f"{json.dumps(posting)}</script><p>The platform team hires an engineer "
                "to run Kubernetes clusters for warehouse robotics.</p>",
            )
        return target, "application/xml", "<urlset/>"

    monkeypatch.setattr(gtm_connector, "fetch", fetch)
    tools = PheasantTools(loaded_config)
    kb = loaded_config.knowledge_base_id
    app = create_app(loaded_config)
    with TestClient(app) as client:
        created = client.post(
            "/gtm/collections",
            json={
                "name": SOURCE,
                "target": {"company": "Acme", "website": SITE, "urls": [job], "search": False},
                "sync_now": False,
            },
        )
        assert created.status_code == 200, created.text
    SourceRegistry(loaded_config, tools.state).adopt(SOURCE)
    tools.engine.sync_source(SOURCE, "incremental")
    [live] = [row for row in observations.summary(tools.state, SOURCE, "") if row["url"] == job]
    assert live["status"] == "live" and live["ended_at"] is None

    state["posting"] = "deleted"
    tools.engine.sync_source(SOURCE, "incremental")
    [gone] = [row for row in observations.summary(tools.state, SOURCE, "") if row["url"] == job]
    assert gone["status"] == "gone"
    assert gone["content_sha256"] == live["content_sha256"]
    assert gone["first_seen"] == live["first_seen"]
    assert gone["last_seen"] == live["last_seen"]
    assert "404" in gone["end_reason"]

    found = json.dumps(
        tools.search_context(kb, "Kubernetes warehouse robotics", source_name=SOURCE, mode="text")
    )
    assert "history/" in found
    assert "/pages/" not in found
    # A recheck that finds the same state writes nothing.
    assert tools.engine.sync_source(SOURCE, "incremental").indexed_artifacts == 0


def test_gtm_sources_sync_on_demand_unless_an_interval_is_given(loaded_config: PheasantConfig):
    from pheasant_gtm import catalog_store

    from pheasant.sync.pipeline import runs_automatically

    tools = PheasantTools(loaded_config)

    def source(name):
        # As every process reads it: the stored config, validated.
        payload = json.loads(tools.state.get_source(name)["config_json"])
        return PheasantConfig.model_validate({"sources": [payload]}).sources[0]

    def refresh_seconds(name, company):
        rows = tools.state.rows(
            "SELECT refresh_seconds FROM gtm_catalog_companies WHERE source_id=? AND company_id=?",
            (name, company),
        )
        return rows[0]["refresh_seconds"]

    target = {"company": "Acme Systems", "website": SITE, "search": False}
    with TestClient(create_app(loaded_config)) as client:

        def register(**body):
            reply = client.post("/gtm/collections", json={"sync_now": False, **body})
            assert reply.status_code == 200, reply.text

        # A single-company source: on demand by default, scheduled when asked.
        register(name=SOURCE, target=target)
        assert source(SOURCE).sync.schedule == "manual"
        assert not runs_automatically(source(SOURCE))
        register(name="acme-daily", target=target, refresh_interval_seconds=3600)
        assert source("acme-daily").sync.schedule == "auto"
        assert source("acme-daily").sync.min_interval_seconds == 3600
        assert runs_automatically(source("acme-daily"))

        # A catalog: a company without an interval is never due by the clock.
        register(name="companies", company_id="acme", target=target)
        assert source("companies").sync.schedule == "manual"
        assert refresh_seconds("companies", "acme") is None
        register(
            name="companies",
            company_id="bravo",
            target={**target, "company": "Bravo", "website": "https://bravo.example/"},
            refresh_interval_seconds=3600,
        )
        assert source("companies").sync.schedule == "auto"
        assert refresh_seconds("companies", "bravo") == 3600
        # Re-registering acme without an interval keeps it on demand.
        register(name="companies", company_id="acme", target={**target, "urls": [NEWS]})
        assert refresh_seconds("companies", "acme") is None

    now = 1_000_000.0
    for row in catalog_store.due(tools.state, "companies", now):
        catalog_store.checked(tools.state, "companies", row, now)
    assert catalog_store.due(tools.state, "companies", now + 1) == []
    later = [row["company_id"] for row in catalog_store.due(tools.state, "companies", now + 7200)]
    assert later == ["bravo"]
    # A requested refresh still reaches the on-demand company.
    assert catalog_store.request_refresh(tools.state, "companies", "acme")
    asked = [row["company_id"] for row in catalog_store.due(tools.state, "companies", now + 1)]
    assert asked == ["acme"]

    # A failed check is tried again after FAILURE_RETRY_SECONDS, interval or
    # not; never at once (an on-demand company's NULL interval once made it so).
    retry = catalog_store.FAILURE_RETRY_SECONDS
    for row in catalog_store.due(tools.state, "companies", now + 7200, refresh_all=True):
        catalog_store.checkpoint(
            tools.state, "companies", row, {**json.loads(row["state_json"] or "{}"), "failed": True}
        )
        catalog_store.checked(tools.state, "companies", row, now + 7200, failed=True)
    assert catalog_store.due(tools.state, "companies", now + 7201) == []
    again = catalog_store.due(tools.state, "companies", now + 7200 + retry)
    assert sorted(row["company_id"] for row in again) == ["acme", "bravo"]


def test_a_verified_refresh_tolerates_a_few_unresolved_transient_reads():
    def run(attempted: int) -> dict:
        tasks = [{"url": f"https://acme.example/{n}", "attempts": 1} for n in range(attempted)]
        return {"tasks": [*tasks, {"url": "https://acme.example/queued", "attempts": 0}]}

    one = {"https://acme.example/0"}
    # A large site: one page in eighty that kept timing out does not fail it.
    assert gtm_connector.tolerable(one, run(80))
    assert gtm_connector.tolerable({f"https://acme.example/{n}" for n in range(16)}, run(80))
    assert not gtm_connector.tolerable({f"https://acme.example/{n}" for n in range(17)}, run(80))
    # A small one cannot spare a page: half of two is not "a few".
    assert not gtm_connector.tolerable(one, run(2))


def test_an_input_source_is_named_as_the_sources_list_shows_it():
    """A pooled knowledge base's web collection is ``<kb>~<name>``, which the
    old name pattern refused before the source was even looked up."""

    from types import SimpleNamespace

    from pheasant_gtm.collection_service import CollectionRequest, _input_source

    from pheasant.services.errors import InvalidRequest

    target = {"company": "Acme", "website": "https://acme.example"}
    for name in ("team-a~web", "docs.example.com", "news feed"):
        assert CollectionRequest(target=target, input_source=name).input_source == name
    context = SimpleNamespace(config=SimpleNamespace(knowledge_base_id="main"))
    assert _input_source(context, "main", None) is None
    assert _input_source(context, "main", "web") == "web"
    assert _input_source(context, "team-a", "web") == "team-a~web"
    assert _input_source(context, "team-a", "team-a~web") == "team-a~web"
    with pytest.raises(InvalidRequest):
        _input_source(context, "team-a", "team-b~web")
    with pytest.raises(InvalidRequest):
        _input_source(context, "main", "team-b~web")
