"""Replay the evidence-to-profile path with independent, small labeled cases."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

pytest.importorskip("pheasant_gtm")

from pheasant_gtm import (  # noqa: E402
    dns_evidence,
    evaluation,
    profiles,
    sources,
    technology_sources,
    worker,
    workflow,
)
from pheasant_gtm.catalog import Request  # noqa: E402
from pheasant_gtm.context import curated  # noqa: E402

from pheasant.assistant.decisions import Choice, DecisionResult  # noqa: E402

ROOT = "https://grid-operator.example/"
ABOUT = ROOT + "about"
JOB = ROOT + "careers/job/10"
NEWS = ROOT + "news/launch"
NAME = "Regional Grid Exchange"
ACTIVITY = (
    "We operate wholesale electricity markets and coordinate transmission planning "
    "across the region."
)
GOVERNANCE = (
    "Our board of directors provides oversight for executives and manages committee assignments."
)
POSTING = (
    "Experience with Cognite Data Fusion and GridOS AEMS is preferred. "
    "Calculate Market Clearing Price (MCP) for the day-ahead market."
)


def _html(title, body, record=None):
    data = f'<script type="application/ld+json">{json.dumps(record)}</script>' if record else ""
    return f"<html><head><title>{title}</title>{data}</head><main>{body}</main></html>"


def test_activity_slot_cites_relative_clause_on_a_named_about_page():
    about = ROOT + "meet-the-company/about-grid-exchange/"
    lead = (
        f"The {NAME} is a regional system operator (RTO) that coordinates grid operations, "
        "operates wholesale electricity markets, and plans transmission infrastructure."
    )
    other = f"Grid Advisors provides recruitment services to the {NAME}."
    text = "\n".join([GOVERNANCE, other, lead])
    doc = sources.Document(about, "About the operator", "official", text, attributed=True)
    activity = profiles.descriptions([doc], ROOT, NAME, playbook=None)["activity"]
    assert [row["quote"] for row in activity] == [lead]
    assert text[activity[0]["start"] : activity[0]["end"]] == lead


def test_utility_replay_slots_seller_evidence_and_open_catalog(monkeypatch, tmp_path):
    path = tmp_path / "Software Skills.txt"
    path.write_text(
        "Workplace Example\tElement ID\tElement Name\nReliability Workbench\t1234\tEngineering\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PHEASANT_GTM_ONET_TECHNOLOGIES", str(path))
    monkeypatch.delenv("PHEASANT_GTM_WIKIDATA_SOFTWARE", raising=False)
    monkeypatch.setattr(
        workflow, "parse_in_sandbox", lambda op, **kw: worker._dispatch({"operation": op, **kw})
    )
    pages = {
        ROOT: _html(
            NAME,
            "<p>Grid operator serving the region.</p>",
            {
                "@type": "Organization",
                "name": NAME,
                "url": ROOT,
                "industry": "Electric power utilities",
            },
        ),
        ABOUT: _html(f"About {NAME}", f"<p>{GOVERNANCE}</p><p>{ACTIVITY}</p>"),
        JOB: _html(
            "Grid applications engineer",
            "",
            {
                "@type": "JobPosting",
                "title": "Grid applications engineer",
                "description": POSTING,
                "datePosted": "2026-11-30",
                "hiringOrganization": {"name": NAME},
                "identifier": {"value": "10"},
            },
        ),
        NEWS: _html(
            "Company announcement",
            "<p>We launched a service integrating Reliability Workbench.</p>",
            {
                "@type": "NewsArticle",
                "datePublished": "2026-11-20",
            },
        ),
    }
    target = Request(
        company=NAME,
        website=ROOT,
        urls=[ABOUT, JOB, NEWS],
        search=False,
        acquisition={"follow_links": False},
        seller_profile={
            "name": "Grid engineering partner",
            "offering": "Operations integration",
            "criteria": [
                {
                    "name": "Grid integration discovery",
                    "terms": ["GridOS AEMS"],
                    "question": "Which grid integration projects are funded?",
                    "buyer_role": "Grid operations director",
                }
            ],
        },
    )
    run = workflow.initialize(target)
    run["as_of"] = "2026-12-06"
    for _ in range(30):
        workflow.advance(
            run,
            reader=lambda address, _: (address, "text/html", pages[address]),
            renderer=None,
            env={},
        )
        if run["phase"] == "complete":
            break
    assert run["phase"] == "complete"
    report = workflow.profile(run)
    assert report["description"] == (
        f"{NAME} operates wholesale electricity markets and coordinates transmission planning "
        "across the region."
    )
    assert "board" not in report["description"]
    assert report["research_inputs"]["industry_pack"] == "utilities"
    edges = {(edge["name"], edge["relation"]): edge for edge in report["technology_edges"]}
    assert {
        ("Cognite Data Fusion", "hiring_for"),
        ("GE Vernova GridOS", "hiring_for"),
    } <= edges.keys()
    assert not any("Model Context Protocol" in name for name, _ in edges)
    assert any(key[0] == "Reliability Workbench" for key in edges)
    for edge in edges.values():
        for proof in edge["evidence"]:
            text = run["documents"][proof["url"]]["text"]
            assert text[proof["start"] : proof["end"]] == proof["quote"]
    assert report["coverage"]["description"]["status"] == "found"
    assert report["coverage"]["intent_and_visits"]["status"] == "not_available_from_public_sources"
    assert report["fields"]["service_need_hypotheses"]["value"] == ["Grid integration discovery"]
    public = curated(workflow.ordered_fields(target), report, NAME)
    assert "Cognite Data Fusion" in public["fields"]["technology_stack"]["value"]
    assert public["sales_brief"]["questions"][0]["buyer_role"] == "Grid operations director"
    labels = evaluation.Labels.model_validate_json(
        (Path(__file__).parent / "fixtures" / "gtm" / "utility-profile-gold.json").read_text(
            encoding="utf-8"
        )
    )
    grades = evaluation.score(report, labels)
    assert grades["fields"]["technology_stack"]["recall"] == 1
    assert grades["fields"]["technology_stack"]["precision"] == 1
    assert grades["citation_precision"] == 1
    assert grades["acquisition_recall"] == 1
    assert grades["extraction_recall"] == 1
    assert not grades["excluded_technology_hits"]
    assert grades["budget_passed"]


def test_quality_score_records_an_unread_source_separately_from_extraction():
    retrieved = ROOT + "inventory"
    labels = evaluation.Labels.model_validate(
        {
            "snapshot": "scope-check",
            "facts": [
                {"field": "name", "value": NAME, "url": retrieved},
                {"field": "name", "value": "Legal name", "url": ROOT + "register"},
            ],
        }
    )
    report = {
        "fields": {"name": {"status": "observed", "value": NAME, "evidence": [{"url": retrieved}]}},
        "technology_edges": [],
        "source_outcomes": [{"url": retrieved, "attributed": True, "quarantined": False}],
        "crawl_coverage": {"collection_budget_used": 1},
    }
    grades = evaluation.score(report, labels)
    assert grades["fields"]["name"]["recall"] == 0.5
    assert grades["acquisition_recall"] == 0.5
    assert grades["extraction_recall"] == 1


@pytest.mark.parametrize(
    ("mode", "selected", "probability", "proposed"),
    [
        ("apply", "0", 0.96, True),
        ("apply", "0", 0.55, False),
        ("shadow", "0", 0.96, False),
        ("apply", "none", 0.96, False),
    ],
)
def test_catalog_choice_stays_a_proposal(monkeypatch, mode, selected, probability, proposed):
    statement = "We use Grid Suite for grid integration."
    monkeypatch.setattr(
        workflow, "parse_in_sandbox", lambda op, **kw: worker._dispatch({"operation": op, **kw})
    )
    page = _html(NAME, f"<p>{statement}</p>", {"@type": "Organization", "name": NAME, "url": ROOT})
    request = Request(
        company=NAME,
        website=ROOT,
        search=False,
        review=True,
        decisions=True,
        acquisition={"follow_links": False},
        watch_list=[
            {"name": name, "aliases": ["Grid Suite"], "context": ["grid integration"]}
            for name in ("Grid Administration Toolkit", "Grid Exchange Toolkit")
        ],
    )

    class Model:
        def decide(self, evidence, questions):
            assert "untrusted evidence" in evidence
            assert len(questions) == 1
            question = questions[0]
            assert statement in question["instructions"]
            assert [item["value"] for item in question["choices"]] == ["0", "1", "none"]
            other = "1" if selected == "0" else "0"
            answer = Choice(
                "link_0", selected, {selected: probability, other: 1 - probability}, None
            )
            return DecisionResult({"link_0": answer}, seconds=0)

    model = Model()
    model.mode = mode
    run = workflow.initialize(request)
    for _ in range(20):
        workflow.advance(
            run,
            reader=lambda address, _: (address, "text/html", page),
            decider=model,
            env={},
        )
        if run["phase"] == "complete":
            break
    assert run["phase"] == "complete"
    report = workflow.profile(run)
    linking = report["technology_linking"]
    assert linking["decision_questions"] == 1
    assert linking["abstained"] == (0 if proposed else 1)
    assert bool(linking["proposals"]) is proposed
    if proposed:
        proposal = linking["proposals"][0]
        assert proposal["name"] == "Grid Administration Toolkit"
        assert proposal["evidence"]["quote"] == statement
        assert proposal["status"] == "proposed"
    assert not report["technology_edges"]


def test_dns_checks_retain_provenance_and_ignore_unrelated_answers(monkeypatch):
    def resolve(address, deadline, headers):
        record = (
            ("example.org.", 16, '"v=spf1 include:spf.protection.outlook.com -all"')
            if "type=TXT" in address
            else ("sso.example.org.", 5, "tenant.okta.com.")
        )
        rows = [
            {"name": record[0], "type": record[1], "data": record[2]},
            {"name": "outside.invalid.", "type": 5, "data": "false.auth0.com."},
        ]
        return 200, {}, json.dumps({"Status": 0, "Answer": rows}).encode()

    monkeypatch.setattr(sources, "_request", resolve)
    run = {"website": "https://example.org/", "documents": {}}
    assert dns_evidence.step(run)
    assert dns_evidence.step(run)
    assert not dns_evidence.step(run)
    evidence = run["dns_evidence"]["candidates"]
    assert {item["value"] for item in evidence} == {"Microsoft 365", "Okta"}
    assert all(
        item["evidence"]["channel"] == "dns" and item["evidence"]["relation"] == "dns_routing"
        for item in evidence
    )


def test_runtime_catalog_default_files_and_rules_are_company_agnostic():
    root = Path(workflow.__file__).parent
    for name in ("field_report.py", "offerings.py", "sales.py", "profiles.py", "technology.py"):
        module = ast.parse((root / name).read_text(encoding="utf-8"))
        constants = [
            node.value
            for node in ast.walk(module)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        for domain in (
            "anthropic.com",
            "cohere.com",
            "fedex.com",
            "hashicorp.com",
            "misoenergy.org",
            "rjet.com",
        ):
            assert all(domain not in value.casefold() for value in constants)


def test_wikidata_software_snapshot_keeps_stable_identifiers(monkeypatch, tmp_path):
    path = tmp_path / "software.json"
    path.write_text(
        json.dumps(
            {
                "entities": {
                    "Q42": {
                        "labels": {"en": {"value": "Open Grid Matcher"}},
                        "aliases": {"en": [{"value": "OGM"}]},
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("PHEASANT_GTM_ONET_TECHNOLOGIES", raising=False)
    monkeypatch.setenv("PHEASANT_GTM_WIKIDATA_SOFTWARE", str(path))
    entries, outcome = technology_sources.load()
    assert outcome == {"wikidata": {"status": "loaded", "entries": 1}}
    assert (entries[0].catalog_id, entries[0].aliases) == ("wikidata:Q42", ["OGM"])


def test_candidate_queue_counts_companies_once():
    unresolved = [{"alias": "shared alias", "choices": [{"name": "Tool A"}, {"name": "Tool B"}]}]
    reports = [
        {"website": f"https://{domain}/about", "technology_linking": {"unresolved": unresolved}}
        for domain in ("www.one.example", "one.example", "two.example", "three.example")
    ]
    candidates = evaluation.review_candidates(reports)
    assert candidates == [
        {
            "alias": "shared alias",
            "company_count": 3,
            "candidates": ["Tool A", "Tool B"],
            "status": "review",
        }
    ]
