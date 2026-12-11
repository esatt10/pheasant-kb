"""GTM narrative fields answered by the region's own workflow over indexed pages.

* The crawl registers pages; the description is **asked of the knowledge base**,
  scoped to that company's pages, with ms-decision-1 judging and the catalog's
  writer writing. A page is indexed only by the pass that admits it, so the
  first pass asks the engine for **one** follow-up pass, which collects
  nothing and answers from the index.
* The search wording names no company, so **one embedding per field serves
  every company** and is kept across processes (``gtm_query_vectors``).
* A rejected answer is asked once of **gpt-6.1-terra**, within a per-pass cap.
* A region with no writer model, or with native answers off, behaves exactly
  as before: no follow-up pass and the packet writer's description.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

pytest.importorskip("pheasant_gtm")

from fastapi.testclient import TestClient  # noqa: E402
from pheasant_gtm import (  # noqa: E402
    collection_service,
    connector,
    enrichment,
    naics,
    native_description,
    runtime,
    worker,
    workflow,
)
from pheasant_gtm.catalog import Enrichment  # noqa: E402

from pheasant.api.app import create_app  # noqa: E402
from pheasant.assistant.decisions import Choice, DecisionResult  # noqa: E402
from pheasant.config.schema import PheasantConfig  # noqa: E402
from pheasant.mcp_server.tools import PheasantTools  # noqa: E402
from pheasant.registry.source_registry import SourceRegistry  # noqa: E402

SITE = "https://native-fixture.example/"
QUOTE = "Acme builds warehouse software with barcode scanning and stock tracking."
ANSWER = (
    "Acme is a warehouse software company whose platform handles barcode scanning "
    "and stock tracking for distributors [1].\n\n"
    "### Customers\n\n"
    "- It sells that platform to regional distributors and retailers [1]."
)
LISTED = (
    "Acme sells these:\n\n"
    "- Barcode scanning: the platform reads barcodes at receiving and picking [1].\n"
    "- **Stock tracking** - it keeps inventory counts current for distributors [1].\n"
    "- Barcode scanning: repeated by the writer, kept once [1].\n"
    "- Other segments: the sources do not identify any beyond distributors [1].\n"
    "- The sources do not name a price for either."
)
BASE = "/gtm/catalogs/native-test/companies/acme"


def _catalog(config) -> Any:
    return PheasantConfig.model_validate(
        {
            "models": {
                "chat": [
                    {"id": "luna", "provider": "azure", "model": "gpt-6-luna"},
                    {"id": "terra", "provider": "azure", "model": "gpt-6.1-terra"},
                ],
                "default_chat": "luna",
                "decisions": [
                    {"id": "luna-decisions", "api": "decisions", "model": "gpt-6-luna"},
                    {"id": "ms-decision-1", "api": "systemone", "model": "ms-decision-1"},
                ],
                "default_decision": "luna-decisions",
                # People may not pick per question here; GTM still picks its own.
                "selectable": False,
            }
        }
    ).models


class Region:
    """The answer service as GTM sees it, recording every question."""

    def __init__(self) -> None:
        self.asked: list[Any] = []
        self.reject: set[str | None] = set()
        #: Models whose answer is accepted from evidence judged insufficient.
        self.thin: set[str | None] = set()
        #: Fields (by their search) answered from evidence judged insufficient.
        self.thin_searches: set[str] = set()
        #: Whether a field asked with the research planner finds what it lacked.
        self.researched_ok = False
        self.listed = LISTED

    def __call__(self, context, request) -> dict:
        self.asked.append(request)
        prefix = request.path_prefix
        rows = context.state.rows(
            "SELECT relative_path FROM artifacts WHERE source_id=? "
            "AND substr(relative_path,1,?)=? ORDER BY relative_path",
            (request.source_name, len(prefix) + 1, f"{prefix}/"),
        )
        assert rows, "a question is asked only once the company's pages are indexed"
        rejected = request.model in self.reject
        researched = (
            request.options.get("planned_queries")
            == native_description.RESEARCH_OPTIONS["planned_queries"]
        )
        thin = request.model in self.thin or (
            request.options.get("search_question") in self.thin_searches
            and not (researched and self.researched_ok)
        )
        itemized = request.question.endswith(native_description._LISTED)
        return {
            "answer": self.listed if itemized else ANSWER,
            "citations": [
                {"index": 1, "relative_path": rows[0]["relative_path"], "snippet": QUOTE}
            ],
            "models": {"chat": request.model, "decision": request.decision_model},
            "decisions": {"accepted": not rejected},
            "degraded": rejected or thin,
            **({"termination_reason": "insufficient_evidence"} if thin else {}),
            "steps": [{"name": "retrieve"}, {"name": "accept"}],
        }


@pytest.fixture()
def region(monkeypatch, loaded_config):
    monkeypatch.setattr(loaded_config.sync.scheduler, "enabled", False)
    monkeypatch.setattr(loaded_config.sync.scheduler, "startup_sync", False)
    monkeypatch.setattr(loaded_config, "models", _catalog(loaded_config))
    monkeypatch.setattr(
        runtime,
        "_parse",
        lambda operation, payload: worker._dispatch({"operation": operation, **payload}),
    )
    monkeypatch.setattr(collection_service, "refresh", lambda *_args: {})
    # The packet writer has no model here: what a description says is the answer's.
    monkeypatch.setattr(enrichment, "resolve_llm", lambda *_args, **_kw: None)
    # The fixture site is a few short pages; the evidence floor has its own test.
    monkeypatch.setattr(enrichment, "MIN_PAGES", 1)
    monkeypatch.setattr(native_description, "writer_available", lambda *_args: True)
    answers = Region()
    monkeypatch.setattr(native_description, "_ask", answers)
    fetched: list[str] = []

    def fetch(address, _robots, **_options):
        fetched.append(address)
        return (
            address,
            "text/html",
            '<title>Acme</title><script type="application/ld+json">'
            f'{{"@type":"Organization","name":"Acme","url":"{SITE}"}}</script>'
            f"<main><h1>About us</h1><p>{QUOTE}</p></main>",
        )

    monkeypatch.setattr(connector, "fetch", fetch)
    tools = PheasantTools(loaded_config)
    client = TestClient(create_app(loaded_config), base_url="http://localhost:8765")
    with client:
        response = client.post(
            "/gtm/collections",
            json={
                "name": "native-test",
                "company_id": "acme",
                "sync_now": False,
                "target": {"company": "Acme", "website": SITE, "search": False},
            },
        )
        assert response.status_code == 200, response.text
        SourceRegistry(loaded_config, tools.state).adopt("native-test")
        yield tools, client, answers, fetched


def test_descriptions_are_answered_from_the_index_after_one_follow_up_pass(region):
    tools, client, answers, fetched = region

    result = tools.engine.sync_source("native-test", "incremental")

    # The first pass admitted the pages; the follow-up described from them.
    first = result.details["follow_up"]["first_pass"]
    assert first["indexed_artifacts"] >= 2
    crawled = len(fetched)
    assert answers.asked, "the follow-up pass must ask the region"
    profile = client.get(BASE).json()
    description = profile["fields"]["description"]
    assert description["detail"]["method"] == "answer"
    # The answer whole, as prose: no keyword-list lead, no markers, no Markdown.
    assert description["value"] == (
        "Acme is a warehouse software company whose platform handles barcode scanning "
        "and stock tracking for distributors. It sells that platform to regional "
        "distributors and retailers."
    )
    assert description["detail"]["statements"][0]["evidence_ids"]
    describer = profile["enrichment"]["describer"]
    assert describer["method"] == "answer" and "description" in describer["fields"]
    assert describer["models"] == ["luna", "ms-decision-1"]
    # Enough was read (the fixture's floor is one page): no low-confidence label.
    assert "confidence" not in profile["enrichment"]

    for request in answers.asked:
        # Judged by ms-decision-1 even though the region's default is another.
        assert request.decision_model == "ms-decision-1"
        assert request.model == "luna"
        assert request.options["decisions"] == "beta"
        assert request.path_prefix == "acme/pages"
        assert request.save is False and request.channel == "gtm"
        assert "Acme" in request.question
        assert "Acme" not in request.options["search_question"]
    searched = [request.options["search_question"] for request in answers.asked]
    assert native_description.TEMPLATES["description"].search in searched
    assert len(searched) == len(set(searched))  # one question per field

    # Unchanged pages, unchanged models: nothing is asked or collected again
    # and no second pass runs.
    asked = len(answers.asked)
    again = tools.engine.sync_source("native-test", "incremental")
    assert "follow_up" not in again.details
    assert len(answers.asked) == asked and len(fetched) == crawled
    assert client.get(BASE).json()["fields"]["description"]["value"] == description["value"]


def test_a_new_describer_reaches_published_companies_without_collecting(region, monkeypatch):
    tools, client, answers, fetched = region
    tools.engine.sync_source("native-test", "incremental")
    asked, crawled = len(answers.asked), len(fetched)
    assert asked

    # A release that changes only how fields are asked: the next incremental
    # sync republishes the company and asks every field again, from the pages
    # it already holds, without waiting for the company's scheduled refresh.
    def fields():
        return [
            request
            for request in answers.asked
            if request.options.get("search_question") != native_description.CLASSIFY.search
        ]

    described = len(fields())
    monkeypatch.setattr(native_description, "VERSION", native_description.VERSION + 1)
    again = tools.engine.sync_source("native-test", "incremental")
    assert again.details["gtm_catalog"]["republished_company_ids"] == ["acme"]
    assert len(fields()) == 2 * described and len(fetched) == crawled
    # The industry is not a description: a new describer does not ask it again.
    assert len(answers.asked) - asked == described

    # Stamped with the describer that wrote it: the pass after asks nothing.
    total = len(answers.asked)
    tools.engine.sync_source("native-test", "incremental")
    assert len(answers.asked) == total


def test_a_republish_reuses_the_answers_it_already_holds(region, monkeypatch):
    tools, client, answers, _fetched = region
    tools.engine.sync_source("native-test", "incremental")
    asked = len(answers.asked)
    description = client.get(BASE).json()["fields"]["description"]["value"]

    # The report changes shape, the describer does not: republished, not asked.
    monkeypatch.setattr(connector.field_report, "VERSION", connector.field_report.VERSION + 1)
    again = tools.engine.sync_source("native-test", "incremental")
    assert again.details["gtm_catalog"]["republished_company_ids"] == ["acme"]
    assert len(answers.asked) == asked
    assert client.get(BASE).json()["fields"]["description"]["value"] == description


def test_a_rejected_answer_keeps_the_one_accepted_before(region, monkeypatch):
    tools, client, answers, _fetched = region
    tools.engine.sync_source("native-test", "incremental")
    accepted = client.get(BASE).json()["fields"]["description"]
    assert accepted["detail"]["method"] == "answer"

    # Asked again and rejected by every model: the accepted answer stands,
    # because the page it cites is still the company's.
    answers.reject = {"luna", "terra"}
    monkeypatch.setattr(native_description, "VERSION", native_description.VERSION + 1)
    asked = len(answers.asked)
    tools.engine.sync_source("native-test", "incremental")
    assert len(answers.asked) > asked
    kept = client.get(BASE).json()["fields"]["description"]
    assert kept["value"] == accepted["value"]
    assert kept["detail"]["method"] == "answer"


def test_an_accepted_answer_from_thin_evidence_is_published_with_low_confidence(region):
    # Prod pre.12: Chevron's description was right and accepted, but its
    # sources did not say who it sells to, so sufficiency judged the evidence
    # thin and the company was published with no description at all.
    tools, client, answers, _fetched = region
    answers.thin = {"luna", "terra"}

    tools.engine.sync_source("native-test", "incremental")

    profile = client.get(BASE).json()
    assert profile["fields"]["description"]["detail"]["method"] == "answer"
    assert profile["enrichment"]["confidence"] == "low"
    reason = profile["enrichment"]["confidence_reason"]
    assert reason.startswith("the sources did not cover everything") and "description" in reason
    # The company is named only for what says what it is; each thin field
    # carries its own label.
    assert "products_services" not in reason
    for key in ("description", "products_services"):
        assert profile["fields"][key]["confidence_label"] == "low"
        assert profile["fields"][key]["confidence_reason"] == enrichment.THIN_REASON


def test_a_thin_field_beside_a_full_description_is_labelled_on_its_own(region):
    # Prod pre.13: twelve of seventeen companies were labelled low because a
    # technology stack or a list of needs was thin beside a full description.
    tools, client, answers, _fetched = region
    answers.thin_searches = {native_description.TEMPLATES["products_services"].search}

    tools.engine.sync_source("native-test", "incremental")

    profile = client.get(BASE).json()
    assert "confidence" not in profile["enrichment"]
    assert profile["fields"]["products_services"]["confidence_label"] == "low"
    assert "confidence_label" not in profile["fields"]["description"]
    assert "(low confidence: " in client.get(BASE).json()["markdown"]


def test_an_item_noting_what_its_sources_lack_still_names_the_item(region):
    # Prod pre.13: every product line of an accepted answer ended "...; the
    # sources do not specify their uses", and the rule that drops a line
    # naming nothing ("Other segments: the sources do not identify any")
    # dropped them all, so the company was published with no products.
    tools, client, answers, _fetched = region
    answers.listed = (
        "- Barcode scanning: the platform reads barcodes; the sources do not say where [1].\n"
        "- Stock tracking: it keeps inventory counts current, though the sources do not"
        " specify how [1].\n"
        "- Other segments: the sources do not identify any beyond distributors [1].\n"
    )

    tools.engine.sync_source("native-test", "incremental")

    row = client.get(BASE).json()["fields"]["products_services"]
    assert row["value"] == ["Barcode scanning", "Stock tracking"]
    assert [item["text"] for item in row["detail"]["statements"]][:2] == [
        "Barcode scanning: the platform reads barcodes.",
        "Stock tracking: it keeps inventory counts current.",
    ]


def test_a_publishable_answer_read_as_nothing_is_asked_once_more_under_a_new_reading(
    region, monkeypatch
):
    # The answers cached under the reading that dropped every gap-noting item
    # were accepted, so nothing else would ever ask them again.
    tools, client, answers, _fetched = region
    # Thin, as on prod: an answer accepted from evidence the judge called short
    # is stored as degraded, so "accepted" alone never named it.
    answers.thin_searches = {native_description.TEMPLATES["products_services"].search}
    said = native_description._said
    monkeypatch.setattr(native_description, "PARSED", 1)
    monkeypatch.setattr(native_description, "_said", lambda line: None)
    tools.engine.sync_source("native-test", "incremental")
    assert not client.get(BASE).json()["fields"]["products_services"].get("value")
    asked = len(answers.asked)

    monkeypatch.setattr(native_description, "PARSED", 2)
    monkeypatch.setattr(native_description, "_said", said)
    monkeypatch.setattr(connector.field_report, "VERSION", connector.field_report.VERSION + 1)
    tools.engine.sync_source("native-test", "incremental")
    # Every list field was read as nothing; each, and nothing else, is asked again.
    again = len(answers.asked)
    assert asked < again < 2 * asked
    assert client.get(BASE).json()["fields"]["products_services"]["value"]

    # Read under the current rule: reused from here on, whatever it held.
    monkeypatch.setattr(connector.field_report, "VERSION", connector.field_report.VERSION + 1)
    tools.engine.sync_source("native-test", "incremental")
    assert len(answers.asked) == again


def test_a_thin_answer_from_a_failed_search_is_still_discarded(region, monkeypatch):
    tools, client, answers, _fetched = region
    answers.thin = {"luna", "terra"}

    def failed_arm(context, request):
        return {**answers(context, request), "retrieval_arm_failures": ["vector"]}

    monkeypatch.setattr(native_description, "_ask", failed_arm)
    tools.engine.sync_source("native-test", "incremental")
    profile = client.get(BASE).json()
    assert profile["fields"]["description"].get("detail", {}).get("method") != "answer"


def test_an_answer_rejected_under_an_earlier_rule_is_asked_once_more(region, monkeypatch):
    tools, client, answers, _fetched = region
    answers.reject = {"luna", "terra"}
    tools.engine.sync_source("native-test", "incremental")
    asked = len(answers.asked)

    # Unchanged pages, same rule: a rejected answer is not asked again.
    monkeypatch.setattr(connector.field_report, "VERSION", connector.field_report.VERSION + 1)
    tools.engine.sync_source("native-test", "incremental")
    assert len(answers.asked) == asked

    # A new rule for what is publishable: each rejected answer is asked once more.
    monkeypatch.setattr(native_description, "JUDGED", native_description.JUDGED + 1)
    monkeypatch.setattr(connector.field_report, "VERSION", connector.field_report.VERSION + 2)
    answers.reject = set()
    tools.engine.sync_source("native-test", "incremental")
    assert len(answers.asked) > asked
    assert client.get(BASE).json()["fields"]["description"]["detail"]["method"] == "answer"


def test_kept_claims_need_every_cited_page():
    pages = {"a": {"url": "https://x.example/a"}}
    held = {"text": "Held.", "citations": [{"url": "https://x.example/a"}]}
    gone = {
        "text": "Gone.",
        "citations": [{"url": "https://x.example/a"}, {"url": "https://x.example/b"}],
    }
    assert native_description._still_cited([held, gone], pages) == [held]
    assert native_description._still_cited(None, pages) == []


def test_a_rejected_description_is_asked_of_the_stronger_model_within_its_cap(region):
    tools, client, answers, _fetched = region
    answers.reject = {"luna"}

    tools.engine.sync_source("native-test", "incremental")

    description_asks = [
        request
        for request in answers.asked
        if request.options["search_question"] == native_description.TEMPLATES["description"].search
    ]
    assert [request.model for request in description_asks] == ["luna", "terra"]
    # Only description escalates by default; the other rejected fields do not.
    escalated = [request for request in answers.asked if request.model == "terra"]
    assert len(escalated) == 1
    profile = client.get(BASE).json()
    assert profile["fields"]["description"]["detail"]["method"] == "answer"
    assert profile["enrichment"]["describer"]["escalated"] == ["description"]
    assert profile["fields"]["about"].get("detail", {}).get("method") != "answer"


def test_the_escalation_budget_is_shared_and_spent_once():
    budget = native_description.Budget(2)
    assert [budget.take() for _ in range(4)] == [True, True, False, False]
    assert budget.used == 2


def test_without_a_writer_model_nothing_waits_and_no_follow_up_runs(region, monkeypatch):
    tools, client, answers, _fetched = region
    monkeypatch.setattr(native_description, "writer_available", lambda *_args: False)

    result = tools.engine.sync_source("native-test", "incremental")

    assert "follow_up" not in result.details
    assert not answers.asked
    assert (
        client.get(BASE).json()["fields"]["description"].get("detail", {}).get("method") != "answer"
    )


def test_a_company_with_little_to_read_is_described_with_low_confidence(region, monkeypatch):
    # A bot wall or a maintenance page left a few short pages (prod,
    # 2026-12-08). They used to go undescribed; a description of what little
    # was read is still worth having, so it is written and published with low
    # confidence saying how little that was (2026-12-09).
    tools, client, answers, _fetched = region
    monkeypatch.setattr(enrichment, "MIN_PAGES", 6)

    result = tools.engine.sync_source("native-test", "incremental")

    assert result.details.get("follow_up"), "the description is answered from the index"
    assert answers.asked
    profile = client.get(BASE).json()
    assert profile["enrichment"]["confidence"] == "low"
    assert "page(s)" in profile["enrichment"]["confidence_reason"]
    assert profile["fields"]["description"].get("detail", {}).get("method") == "answer"
    (acme,) = client.get("/gtm/collections/native-test").json()["companies"]
    assert acme["description"]["confidence"] == "low"
    assert "page(s)" in acme["description"]["confidence_reason"]


def test_a_company_with_nothing_to_read_is_not_described(region, monkeypatch):
    # No page with any text: neither writer has anything to cite.
    tools, client, answers, _fetched = region
    monkeypatch.setattr(enrichment, "_read_volume", lambda _pages: (0, 0))

    result = tools.engine.sync_source("native-test", "incremental")

    assert "follow_up" not in result.details
    assert not answers.asked
    profile = client.get(BASE).json()
    assert profile["enrichment"]["status"] == "too_little_evidence"
    assert profile["fields"]["description"].get("detail", {}).get("method") != "answer"

    # The collection says so beside each company, failed ones with their reason.
    standing = client.get("/gtm/collections/native-test").json()
    (acme,) = standing["companies"]
    assert acme["status"] == "published" and acme["description"]["status"] == "too_little_evidence"
    assert standing["company_counts"] == {"published": 1}
    record = json.loads(
        tools.state.rows("SELECT state_json FROM gtm_catalog_companies WHERE company_id='acme'")[0][
            "state_json"
        ]
    )
    record.update(
        failed=True,
        failure={
            "at": 1.0,
            "reason": "identity_unresolved",
            "identity": "unresolved",
            "failed_reads": ["https://a", "https://b"],
            "errors": [{"stage": f"s{i}", "target": "t", "reason": f"r{i}"} for i in range(5)],
        },
    )
    tools.state.execute(
        "UPDATE gtm_catalog_companies SET state_json=? WHERE company_id='acme'",
        (json.dumps(record),),
    )
    (acme,) = client.get("/gtm/collections/native-test").json()["companies"]
    assert acme["status"] == "failed" and acme["published"] is True
    assert acme["failure"]["reason"] == "identity_unresolved"
    assert acme["failure"]["failed_reads"] == 2
    assert [error["stage"] for error in acme["failure"]["last_errors"]] == ["s2", "s3", "s4"]


def test_a_catalog_sync_asks_its_judge_the_industry_question_alone(region, monkeypatch):
    # Catalog collection asks no review questions, so the NAICS question used
    # to go unasked and a rule guess was published. The describer's judge
    # (ms-decision-1) is handed to that one question.
    tools, _client, _answers, _fetched = region
    judge, judged = object(), []
    monkeypatch.setattr(native_description, "classifier", lambda *_args: judge)
    monkeypatch.setattr(
        workflow, "_review_naics", lambda _run, _fields, decider: judged.append(decider)
    )

    tools.engine.sync_source("native-test", "incremental")

    assert judged == [judge]


@pytest.mark.parametrize(
    ("pages", "low", "nothing"),
    [
        ({"a": {"text": "x" * 100}}, True, False),
        ({str(i): {"text": "x" * 10} for i in range(6)}, False, False),
        ({"a": {"text": "x" * 64_000}}, False, False),
        ({"a": {"text": "  "}}, True, True),
        ({}, True, True),
    ],
)
def test_the_evidence_floor_is_pages_or_text(pages, low, nothing):
    assert (enrichment.low_evidence(pages) is not None) is low
    assert (enrichment.too_little_evidence(pages) is not None) is nothing


def test_native_answers_can_be_turned_off_per_target(region):
    tools, _client, answers, _fetched = region
    row = tools.state.rows(
        "SELECT settings_json FROM gtm_catalog_companies WHERE company_id='acme'"
    )[0]
    settings = json.loads(row["settings_json"])
    settings["target"]["enrichment"] = {"enabled": True, "native": False}
    tools.state.execute(
        "UPDATE gtm_catalog_companies SET settings_json=?, checked_at=NULL WHERE company_id='acme'",
        (json.dumps(settings, sort_keys=True, separators=(",", ":")),),
    )

    result = tools.engine.sync_source("native-test", "incremental")

    assert "follow_up" not in result.details
    assert not answers.asked


class _Vectors:
    def __init__(self, space=("openai", "", "text-embedding-3-small", 3)) -> None:
        self.space = space
        self.cache: dict[str, list[float]] = {}
        self.embedded: list[list[str]] = []

    def embedding_identity(self):
        return self.space

    def cached_query_vector(self, query):
        return self.cache.get(query)

    def seed_query_vector(self, query, vector):
        self.cache[query] = vector

    def embed_queries(self, queries):
        self.embedded.append(list(queries))
        return [[float(len(query)), 0.0, 1.0] for query in queries]


class _Searcher:
    def __init__(self, vectors) -> None:
        self.vector = vectors


def test_template_vectors_are_embedded_once_and_outlive_the_process(loaded_config):
    tools = PheasantTools(loaded_config)
    searches = [template.search for template in native_description.TEMPLATES.values()]

    first = _Vectors()
    assert native_description.seed_vectors(tools.state, _Searcher(first), searches) == len(searches)
    assert first.embedded == [searches]  # one provider request for every template
    assert native_description.seed_vectors(tools.state, _Searcher(first), searches) == 0

    # A new process (a sync child) reads them back and embeds nothing.
    later = _Vectors()
    assert native_description.seed_vectors(tools.state, _Searcher(later), searches) == 0
    assert later.embedded == [] and later.cache == first.cache

    # Another embedding space is another set of vectors.
    other = _Vectors(space=("openai", "", "text-embedding-3-large", 3))
    native_description.seed_vectors(tools.state, _Searcher(other), searches[:1])
    assert other.embedded == [searches[:1]]


def test_the_vector_searchers_seeded_query_is_the_one_a_search_reuses():
    from pheasant.search.vector_store import VectorSearcher

    class Embedder:
        provider, base_url, model, dimensions = "openai", "", "m", 3
        calls: list[list[str]] = []

        def embed(self, texts):
            self.calls.append(list(texts))
            return [[1.0, 0.0, 0.0] for _ in texts]

    embedder = Embedder()
    searcher = VectorSearcher(embedder, store=None, state=None)
    assert searcher.embedding_identity() == ("openai", "", "m", 3)
    searcher.seed_query_vector("what the company does", [0.0, 1.0, 0.0])
    assert searcher.embed_query("what the company does") == [0.0, 1.0, 0.0]
    assert embedder.calls == []
    assert searcher.cached_query_vector("something else") is None


def test_model_selection_prefers_the_named_models_and_honours_explicit_choices(loaded_config):
    catalog = _catalog(loaded_config)
    view = type("View", (), {"models": catalog})()
    chosen = native_description.models(view, Enrichment())
    assert (chosen.writer, chosen.decision, chosen.escalation) == (
        "luna",
        "ms-decision-1",
        "terra",
    )
    pinned = native_description.models(
        view,
        Enrichment(decision_model="luna-decisions", escalation_model="off", model="terra"),
    )
    assert (pinned.writer, pinned.decision, pinned.escalation) == (
        "terra",
        "luna-decisions",
        None,
    )
    missing = native_description.models(view, Enrichment(decision_model="nope"))
    assert missing.decision is None  # the region's default judge, never a guess


def test_a_field_of_several_values_is_asked_as_items_and_filled_by_them(region):
    tools, client, answers, _fetched = region

    tools.engine.sync_source("native-test", "incremental")

    profile = client.get(BASE).json()
    listed = {
        key
        for key, row in profile["fields"].items()
        if row["definition"]["multiple"] and row["definition"]["type"] == "text"
    }
    questions = {request.options["search_question"]: request.question for request in answers.asked}
    products = native_description.TEMPLATES["products_services"].search
    assert questions[products].endswith(native_description._LISTED)
    description = native_description.TEMPLATES["description"].search
    assert questions[description].endswith(native_description._PLAIN)
    filled = [
        key
        for key in listed
        if profile["fields"][key].get("detail", {}).get("method") == "answer"
        and profile["fields"][key]["value"] == ["Barcode scanning", "Stock tracking"]
    ]
    # The fixture's one page names no products by heading: the items fill it.
    assert "products_services" in filled
    row = profile["fields"]["products_services"]
    assert row["status"] == "observed" and "reason" not in row
    assert [item["text"] for item in row["detail"]["statements"]][:2] == [
        "Barcode scanning: the platform reads barcodes at receiving and picking.",
        "Stock tracking - it keeps inventory counts current for distributors.",
    ]


@pytest.mark.parametrize(
    ("line", "item"),
    [
        ("Supply chain advisory: assessments and roadmaps.", "Supply chain advisory"),
        ("ERP selection — choosing a system that fits.", "ERP selection"),
        ("Managed services - ongoing support after go-live.", "Managed services"),
        ("It also offers training to customers' staff.", None),
        ("Co-located teams: x", "Co-located teams"),
    ],
)
def test_an_item_is_named_by_the_words_before_its_separator(line, item):
    assert native_description._item(line) == item


def _research_asks(answers, search):
    return [
        request
        for request in answers.asked
        if request.options.get("search_question") == search
        and request.options.get("planned_queries")
        == native_description.RESEARCH_OPTIONS["planned_queries"]
    ]


def test_a_weak_field_is_researched_with_the_planner_and_the_better_answer_kept(region):
    # Prod pre.15: Fifth Third's products search ran one query, found its
    # naming rights, and settled for that. A field one search answers thinly is
    # asked once more with the answer service's research planner.
    tools, client, answers, _fetched = region
    products = native_description.TEMPLATES["products_services"].search
    answers.thin_searches = {products}
    answers.researched_ok = True

    tools.engine.sync_source("native-test", "incremental")

    assert len(_research_asks(answers, products)) == 1
    # A field one search answered fully is not researched.
    description = native_description.TEMPLATES["description"].search
    assert not _research_asks(answers, description)
    row = client.get(BASE).json()["fields"]["products_services"]
    assert row["value"] and "confidence_label" not in row
    asked = len(answers.asked)

    # Unchanged pages: the researched answer is kept, nothing is asked again.
    tools.engine.sync_source("native-test", "incremental")
    assert len(answers.asked) == asked


def test_research_that_finds_no_more_keeps_the_first_answer(region):
    tools, client, answers, _fetched = region
    products = native_description.TEMPLATES["products_services"].search
    answers.thin_searches = {products}

    tools.engine.sync_source("native-test", "incremental")

    assert len(_research_asks(answers, products)) == 1
    row = client.get(BASE).json()["fields"]["products_services"]
    assert row["value"] and row["confidence_label"] == "low"


class _Judge:
    """Walks toward ``target``; at a level offering every code in ``split``,
    divides its belief among them instead."""

    mode = "on"

    def __init__(self, target, split=None):
        self.target, self.split = target, split or {}
        self.asked: list[list[str]] = []
        self.described: dict[str, str] = {}

    def decide(self, evidence, questions):
        assert "untrusted evidence" in evidence
        offered = [item["value"] for item in questions[0]["choices"]]
        self.asked.append(offered)
        self.described.update(
            (item["value"], item["description"]) for item in questions[0]["choices"]
        )
        if self.split and set(self.split) <= set(offered):
            weights = dict(self.split)
        else:
            toward = next(
                (code for code in offered if naics.contains(code, self.target)), "insufficient"
            )
            weights = (
                {toward: 0.96, "insufficient": 0.04}
                if toward != "insufficient"
                else {"insufficient": 0.96}
            )
        best = max(weights, key=weights.get)
        return DecisionResult({"naics": Choice("naics", best, weights, None)}, seconds=0)


def test_the_industry_is_answered_from_the_index_and_judged(region, monkeypatch):
    # Wikidata is one source among the folder's documents, not an override:
    # the industry is asked of the index like any field, and the judge walks
    # the NAICS tree to the code that answer describes.
    tools, client, answers, _fetched = region
    judge = _Judge("513210")
    monkeypatch.setattr(native_description, "classifier", lambda *_args: judge)

    tools.engine.sync_source("native-test", "incremental")

    classify = [
        request
        for request in answers.asked
        if request.options.get("search_question") == native_description.CLASSIFY.search
    ]
    assert len(classify) == 1
    assert classify[0].path_prefix == "acme/pages"
    assert (
        classify[0].options["planned_queries"]
        == native_description.RESEARCH_OPTIONS["planned_queries"]
    )
    # Sectors, then 51's subsectors, then 513's groups; 5132 has one industry.
    assert len(judge.asked) == 3 and "51" in judge.asked[0] and "513" in judge.asked[1]
    profile = client.get(BASE).json()
    assert profile["fields"]["naics_code"]["value"] == "513210"
    assert profile["classification"]["method"] == "answer"
    assert profile["classification"]["basis"][0]["evidence_urls"]
    assert "indexed pages and reference works" in profile["markdown"]

    # Unchanged pages: neither asked nor judged again.
    asked, judged = len(answers.asked), len(judge.asked)
    tools.engine.sync_source("native-test", "incremental")
    assert (len(answers.asked), len(judge.asked)) == (asked, judged)


def test_a_reply_the_workflow_wrote_after_failing_is_not_an_answer(monkeypatch):
    # The agentic workflow that fails (a recursion limit, a model error)
    # falls back to one search and says so in `error`. Read as a rejected
    # answer it was cached as "not settled" under the pages' key and never
    # asked again; it is not an answer, so the field is asked on a later pass.
    import pheasant.services.assistant as assistant

    replies = iter(
        [
            {"answer": "Fallback.", "error": "GraphRecursionError", "degraded": True},
            {"answer": "Answered.", "degraded": False},
        ]
    )
    monkeypatch.setattr(assistant, "answer", lambda _context, _request: next(replies))

    assert native_description._ask(None, None) is None
    assert native_description._ask(None, None) == {"answer": "Answered.", "degraded": False}


def test_an_answered_industry_stands_through_a_refresh_whose_question_fails(region, monkeypatch):
    tools, client, answers, _fetched = region
    monkeypatch.setattr(native_description, "classifier", lambda *_args: _Judge("513210"))
    tools.engine.sync_source("native-test", "incremental")
    assert client.get(BASE).json()["classification"]["method"] == "answer"

    # A new rule asks again, the region fails to answer, and the company is
    # researched afresh: the industry answered before is still the one published.
    monkeypatch.setattr(native_description, "CLASSIFIED", native_description.CLASSIFIED + 1)
    original = answers.__class__.__call__

    def failing(self, context, request):
        if request.options.get("search_question") == native_description.CLASSIFY.search:
            self.asked.append(request)
            return None
        return original(self, context, request)

    monkeypatch.setattr(answers.__class__, "__call__", failing)
    asked = len(answers.asked)
    tools.engine.sync_source("native-test", "full")

    assert len(answers.asked) > asked
    profile = client.get(BASE).json()
    assert profile["classification"]["method"] == "answer"
    assert profile["fields"]["naics_code"]["value"] == "513210"


@pytest.mark.parametrize("answered_before", [False, True])
def test_only_an_old_unsettled_industry_is_retried_on_refresh(region, monkeypatch, answered_before):
    tools, client, answers, _fetched = region
    current_revision = native_description.UNSETTLED_REVISION
    monkeypatch.setattr(native_description, "UNSETTLED_REVISION", current_revision - 1)
    split = None if answered_before else {"51": 0.5, "54": 0.45, "insufficient": 0.05}
    monkeypatch.setattr(native_description, "classifier", lambda *_args: _Judge("513210", split))
    tools.engine.sync_source("native-test", "incremental")
    initial = client.get(BASE).json().get("classification") or {}
    assert (initial.get("method") == "answer") == answered_before

    monkeypatch.setattr(native_description, "UNSETTLED_REVISION", current_revision)
    monkeypatch.setattr(native_description, "classifier", lambda *_args: _Judge("513210"))
    answers.asked.clear()
    tools.engine.sync_source("native-test", "full")

    asked = [
        request
        for request in answers.asked
        if request.options.get("search_question") == native_description.CLASSIFY.search
    ]
    assert len(asked) == (0 if answered_before else 1)
    profile = client.get(BASE).json()
    assert profile["classification"]["method"] == "answer"
    assert profile["fields"]["naics_code"]["value"] == "513210"


def test_an_industry_the_judge_cannot_settle_leaves_the_research_workflows(region, monkeypatch):
    tools, client, answers, _fetched = region
    monkeypatch.setattr(
        native_description,
        "classifier",
        lambda *_args: _Judge("513210", split={"51": 0.5, "54": 0.45, "insufficient": 0.05}),
    )

    tools.engine.sync_source("native-test", "incremental")

    profile = client.get(BASE).json()
    assert (profile.get("classification") or {}).get("method") != "answer"


def test_the_walk_goes_as_deep_as_the_judge_is_sure_and_names_what_split_it():
    # Tyson: beef, pork and chicken are two industries of one group.
    judge = _Judge("311615", split={"311611": 0.5, "311615": 0.45, "insufficient": 0.05})
    review = workflow.descend_naics(judge, ["Tyson produces beef, pork and chicken."])
    assert review["status"] == "proposed" and review["code"] == "3116"
    assert [level["code"] for level in review["levels"]] == ["31-33", "311", "3116"]
    assert [row["code"] for row in review["split"]] == ["311611", "311615"]
    # MISO: one judgement a level, down to the six-digit industry.
    grid = workflow.descend_naics(_Judge("221121"), ["MISO operates the grid."])
    assert grid["code"] == "221121" and grid["probability"] == 0.96
    # Unsure from the first level: nothing proposed.
    unsure = _Judge("221121", split={"22": 0.6, "48-49": 0.35, "insufficient": 0.05})
    assert workflow.descend_naics(unsure, ["?"])["status"] == "abstained"
    # The sector needs 0.9; below it a settled parent's child needs 0.7 and
    # 0.3 clear (prod pre.17: CBRE's 531 at 0.85 was dropped for 53).
    shy = _Judge("531", split={"53": 0.85, "insufficient": 0.15})
    assert workflow.descend_naics(shy, ["?"])["status"] == "abstained"
    below = _Judge("531", split={"531": 0.85, "532": 0.05, "insufficient": 0.1})
    assert workflow.descend_naics(below, ["CBRE leases and manages property."])["code"] == "531"
    close = _Judge("531", split={"531": 0.65, "532": 0.3, "insufficient": 0.05})
    assert workflow.descend_naics(close, ["?"])["code"] == "53"


def test_the_judge_reads_each_codes_definition_not_only_its_title():
    # Prod pre.17: Basecamp's "web-based software" read as 518210 by title;
    # the definitions draw the line between it and software publishing.
    judge = _Judge("513210")
    workflow.descend_naics(judge, ["Basecamp sells web-based project software."])
    # 5132's one industry is taken without asking; the group carries its
    # definition, and 5182 (Computing Infrastructure) carries its exclusion.
    assert "subscriptions" in judge.described["5132"]
    assert "except software publishing" in naics.described("5182")
    # A group the Census leaves undefined is described by its industries.
    assert "Poultry Processing" in naics.described("3116")
    assert naics.described("51").startswith("Information. ")


def test_an_answer_that_stops_above_researchs_code_confirms_it(region, monkeypatch):
    # Caterpillar: research held 333120; the judge, split between
    # construction and mining machinery, stopped at 3331 above it. A walk
    # that stops above research's code confirms it rather than replacing it
    # with less.
    tools, _client, _answers, _fetched = region
    judge = _Judge("513210", split={"513": 0.48, "518": 0.47, "insufficient": 0.05})
    monkeypatch.setattr(native_description, "classifier", lambda *_args: judge)
    original, returned = native_description.classify, []

    def researched_513210(config, state, searcher, policy, report, *args, **kwargs):
        held = {**naics.classification("513210", "inferred"), "method": "activity_rules"}
        result = original(
            config, state, searcher, policy, {**report, "classification": held}, *args, **kwargs
        )
        returned.append(result)
        return result

    monkeypatch.setattr(native_description, "classify", researched_513210)
    tools.engine.sync_source("native-test", "incremental")

    kept = [result for result in returned if result is not None]
    assert kept and judge.asked == [judge.asked[0], judge.asked[1]]
    assert kept[-1]["classification"] is None
    assert kept[-1]["trace"]["confirmed"] == "513210"


def test_an_operators_or_a_stated_code_is_never_asked_again():
    for source in ("operator", "reported", "manual"):
        report = {"company": "Acme", "classification": {"source": source, "code": "541512"}}
        assert (
            native_description.classify(
                object(),
                None,
                object(),
                Enrichment(),
                report,
                {},
                {},
                source="s",
                company_id="acme",
            )
            is None
        )


class _Fixed:
    mode = "on"

    def __init__(self, weights):
        self.weights = weights

    def decide(self, evidence, questions):
        best = max(self.weights, key=self.weights.get)
        return DecisionResult({"naics": Choice("naics", best, self.weights, None)}, seconds=0)


def test_a_sector_and_an_industry_within_it_are_one_answer_to_the_judge():
    judge = _Fixed({"221121": 0.5, "2211": 0.45, "4855": 0.05})
    options = [("2211", "Electric Power"), ("221121", "Transmission"), ("4855", "Charter Bus")]
    review = workflow.decide_naics(judge, ["MISO runs the grid."], options)
    assert review == {"status": "proposed", "code": "221121", "probability": 0.95}
    split = _Fixed({"221121": 0.5, "4855": 0.45, "2211": 0.05})
    assert workflow.decide_naics(split, ["?"], options)["status"] == "abstained"
