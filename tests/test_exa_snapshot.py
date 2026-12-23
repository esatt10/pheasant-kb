from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import time_travel
from pheasant.services import search_providers, web_research
from pheasant.services.errors import ServiceError
from pheasant.sync.connectors import SourceConnector
from pheasant.sync.web_connector import WebCollectionConnector
from pheasant.web import exa
from pheasant.web.arm import WebArm
from tests.fake_exa import FakeExa
from tests.test_exa_provider_chain import FakeSearx, _home, _rows, fake, searx, tools
from tests.test_exa_web_answers import GuardedReader, _augment

__all__ = ["fake", "searx", "tools"]

THEN = "2026-06-01T23:59:59Z"
INDEXED = "2026-09-01T00:00:00Z"
SITE = "https://docs.example.com"


def _source(tools: PheasantTools, pages: dict[str, str], at: str = INDEXED) -> str:
    kb, _ = _home(tools)
    tools.register_source(
        kb, "web", "web_collection", urls=[f"{SITE}/{name}" for name in pages], sync_now=False
    )
    for name, text in pages.items():
        relative = f"docs.example.com/{name}.txt"
        digest = hashlib.sha256(text.encode()).hexdigest()
        artifact = {
            "id": f"file:web:{relative}:branch=none",
            "source_id": "web",
            "type": "document",
            "path": f"{SITE}/{name}",
            "relative_path": relative,
            "mime_type": "text/html",
            "size_bytes": len(text),
            "sha256": digest,
            "mtime": None,
            "git_branch": None,
            "git_commit": None,
            "last_indexed_at": at,
            "status": "indexed",
            "acl": None,
        }
        chunk = {
            "id": f"chunk:web:{relative}:sha256={digest}:chunk=0000",
            "artifact_id": artifact["id"],
            "source_id": "web",
            "chunk_index": 0,
            "heading_path": None,
            "start_line": 1,
            "end_line": 1,
            "text": text,
            "text_hash": digest,
            "summary": text[:240],
            "token_estimate": 10,
            "page_start": None,
            "page_end": None,
        }
        tools.state.replace_artifact_chunks(artifact, [chunk])
    return kb


def _past(texts: dict[str, str]) -> Any:
    def answer(body: dict[str, Any]) -> dict[str, Any]:
        held = [u for u in body["urls"] if u in texts]
        return {
            "requestId": "req-past",
            "results": [{"id": u, "url": u, "title": "Then", "text": texts[u]} for u in held],
            "statuses": [
                {"id": u, "status": "error", "error": {"tag": "CONTENT_NOT_CACHED"}}
                for u in body["urls"]
                if u not in texts
            ],
            "costDollars": {"total": 0.001 * len(held)},
        }

    return answer


def _calls(fake: FakeExa, route: str) -> list[dict[str, Any]]:
    return [r for r in fake.requests if r["route"] == route]


def test_a_latest_search_sends_no_snapshot(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["exa", "searxng"])
    search_providers.provider_chain(tools.services, kb, "answer").search("pheasants", 5)
    assert "snapshotAsOf" not in json.dumps(fake.requests[0]["body"])


def test_a_dated_search_goes_to_exa_alone_with_its_date(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["searxng", "exa"], exa_passages=False)
    chain = search_providers.provider_chain(tools.services, kb, "answer", as_of=THEN)
    hits = chain.search("pheasants", 5)
    body = fake.requests[0]["body"]
    assert body["contents"]["snapshotAsOf"] == THEN
    assert "maxAgeHours" not in body["contents"] and "livecrawl" not in body["contents"]
    assert body["type"] in {"auto", "fast"} and "category" not in body
    assert hits and all(h.as_of == THEN for h in hits)
    assert searx.queries == []


def test_a_dated_search_that_exa_cannot_do_never_falls_back_to_today(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["exa", "searxng"], mode="always")
    fake.fail("search", 403, times=5, body=b'{"tag": "SNAPSHOT_NOT_ON_PLAN", "error": "no"}')
    guarded = GuardedReader()
    with time_travel.bind(THEN):
        payload, kept = _augment(tools, kb, monkeypatch, guarded)
    assert searx.queries == [] and guarded.urls == [] and kept == []
    assert not payload["citations"]
    assert "plan" in json.dumps(payload["web"])
    assert "refused the key" not in json.dumps(payload["web"])


def test_a_knowledge_base_without_exa_says_the_web_has_no_past(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["searxng"], mode="always")
    with time_travel.bind(THEN):
        payload, _ = _augment(tools, kb, monkeypatch, GuardedReader())
    assert web_research.NOT_DATED in json.dumps(payload["web"])
    assert searx.queries == [] and fake.requests == []


def test_a_dated_answer_cites_pages_as_they_were_and_keeps_none(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["exa"], mode="always", keep=True)
    guarded = GuardedReader()
    with time_travel.bind(THEN):
        payload, kept = _augment(tools, kb, monkeypatch, guarded)
    web = [c for c in payload["citations"] if c.get("type") == "web_page"]
    assert web and all(c["as_of"] == THEN for c in web)
    assert payload["web"]["as_of"] == THEN
    assert guarded.urls == [] and kept == []


def test_the_agentic_arm_dates_every_hit(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["exa", "searxng"], exa_passages=False)
    guarded = GuardedReader()
    arm = WebArm(
        provider=search_providers.provider_chain(tools.services, kb, "agentic", as_of=THEN),
        reader=guarded,
        question="Alpha Beta Gamma",
    )
    hits, _ = arm.run("Alpha Beta Gamma", 5)
    assert hits and all(h["as_of"] == THEN for h in hits)
    assert guarded.urls == []
    assert arm.report()["as_of"] == THEN


def test_a_search_over_the_api_carries_the_date_to_exa(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx, tmp_path: Any
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["exa"], mode="fallback")
    client = TestClient(create_app(tools.config, config_path=str(tmp_path / "p.yaml")))
    found = client.post(
        "/search", json={"query": "alpha beta", "web": True, "as_of": "2026-06-01"}
    ).json()
    assert found["as_of"]["instant"] == THEN
    assert _calls(fake, "search")[0]["body"]["contents"]["snapshotAsOf"] == THEN
    assert found["web"]["as_of"] == THEN
    assert any(row.get("as_of") == THEN for row in found["results"])


def test_past_pages_are_priced_then_stored_and_read_back(
    tools: PheasantTools, fake: FakeExa, tmp_path: Any
) -> None:
    kb = _source(tools, {"pricing": "Costs ninety dollars.", "about": "About us today."})
    fake.routes["contents"] = _past({f"{SITE}/pricing": "It costs forty dollars."})
    client = TestClient(create_app(tools.config, config_path=str(tmp_path / "p.yaml")))
    plan = client.post(
        "/sources/web/past-pages", json={"as_of": "2026-06-01", "dry_run": True}
    ).json()
    assert plan == tools.add_past_pages(kb, "web", "2026-06-01", dry_run=True)
    assert plan["asked"] == 2 and plan["estimate_dollars"] == 0.002
    assert fake.requests == []

    done = client.post("/sources/web/past-pages", json={"as_of": "2026-06-01"}).json()
    body = _calls(fake, "contents")[0]["body"]
    assert body["snapshotAsOf"] == THEN and len(body["urls"]) == 2
    assert [s["url"] for s in done["stored"]] == [f"{SITE}/pricing"]
    assert [m["url"] for m in done["missing"]] == [f"{SITE}/about"]
    assert done["cost_dollars"] == 0.001
    assert _rows(tools)[-1]["feature"] == "page_history"

    path = "docs.example.com/pricing.txt"
    past = tools.read_document(kb, path, as_of="2026-07-15")
    assert past["content"] == "It costs forty dollars."
    assert tools.read_document(kb, path)["content"] == "Costs ninety dollars."
    versions = tools.list_document_versions(kb, path)["versions"]
    assert [(v["origin"], v["from"], v["to"]) for v in versions] == [
        ("indexed", INDEXED, None),
        ("exa_snapshot", THEN, INDEXED),
    ]
    found = tools.search_context(kb, "forty dollars", "text", 5, as_of="2026-07-15")
    assert "forty" in json.dumps(found["results"])

    again = tools.add_past_pages(kb, "web", "2026-06-01", documents=[path])
    assert again["asked"] == 0 and again["already_held"] == 1
    assert len(_calls(fake, "contents")) == 1


def test_two_snapshots_of_one_page_meet_without_overlapping(
    tools: PheasantTools, fake: FakeExa
) -> None:
    kb = _source(tools, {"pricing": "Costs ninety dollars."})
    url = f"{SITE}/pricing"
    path = "docs.example.com/pricing.txt"
    fake.routes["contents"] = _past({url: "It costs sixty dollars."})
    tools.add_past_pages(kb, "web", "2026-07-01")
    fake.routes["contents"] = _past({url: "It costs forty dollars."})
    tools.add_past_pages(kb, "web", "2026-05-01")
    assert "forty" in tools.read_document(kb, path, as_of="2026-06-15")["content"]
    assert "sixty" in tools.read_document(kb, path, as_of="2026-07-15")["content"]


def test_a_secret_on_a_past_page_is_masked_before_it_is_kept(
    tools: PheasantTools, fake: FakeExa
) -> None:
    kb = _source(tools, {"setup": "Set the key in your vault."})
    leaked = "AKIA" + "QWERTYUIOPASDFGH"
    fake.routes["contents"] = _past({f"{SITE}/setup": f"Use the key {leaked} to start."})
    tools.config.security.content_guard.enabled = True
    tools.add_past_pages(kb, "web", "2026-06-01")
    rows = tools.state.rows("SELECT text FROM chunk_versions")
    assert rows and leaked not in str([r["text"] for r in rows])
    assert "[masked:" in str([r["text"] for r in rows])


def test_past_pages_refuse_what_should_not_be_asked(tools: PheasantTools, fake: FakeExa) -> None:
    kb = _source(tools, {"pricing": "Costs ninety dollars."})
    tools.state.execute("UPDATE artifacts SET path='http://wiki.internal/pricing'")
    held = tools.add_past_pages(kb, "web", "2026-06-01")
    assert held["asked"] == 0 and "not a public web page" in held["refused"][0]["reason"]
    assert fake.requests == []
    for bad in ("", "2999-01-01"):
        with pytest.raises(ServiceError):
            tools.add_past_pages(kb, "web", bad)
    tools.state.execute(f"UPDATE artifacts SET path='{SITE}/pricing'")
    fake.fail("contents", 403, body=b'{"tag": "SNAPSHOT_NOT_IN_CONTRACT"}')
    with pytest.raises(ServiceError) as caught:
        tools.add_past_pages(kb, "web", "2026-06-01")
    assert caught.value.code == "PAST_PAGES_UNAVAILABLE"


def test_only_public_web_pages_are_ever_sent_to_exa(
    tools: PheasantTools, fake: FakeExa, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb = _source(tools, {"pricing": "Costs ninety dollars."})
    path = "docs.example.com/pricing.txt"
    assert tools.list_document_versions(kb, path)["document"]["past_pages"] is True
    monkeypatch.setattr(WebCollectionConnector, "is_public_page", SourceConnector.is_public_page)
    assert tools.list_document_versions(kb, path)["document"]["past_pages"] is False
    with pytest.raises(ServiceError):
        tools.add_past_pages(kb, "web", "2026-06-01", dry_run=True)
    assert fake.requests == []


def test_the_kb_cap_stops_past_pages_before_exa_is_called(
    tools: PheasantTools, fake: FakeExa
) -> None:
    kb = _source(tools, {"pricing": "Costs ninety dollars."})
    tools.configure_web_research(kb, exa_monthly_cap_dollars=0.0001)
    with pytest.raises(ServiceError) as caught:
        tools.add_past_pages(kb, "web", "2026-06-01")
    assert "cap" in str(caught.value)
    assert fake.requests == []


def test_every_snapshot_refusal_has_words() -> None:
    assert set(exa.SNAPSHOT_REFUSALS) == {
        "SNAPSHOT_NOT_ON_PLAN",
        "SNAPSHOT_TRIAL_EXHAUSTED",
        "SNAPSHOT_TRIAL_CAP_EXCEEDED",
        "SNAPSHOT_NOT_IN_CONTRACT",
    }


def test_a_gtm_catalog_offers_its_pages_and_not_its_profiles() -> None:
    connector = pytest.importorskip("pheasant_gtm.connector").GTMConnector
    assert connector.is_public_page("acme/pages/pricing-1.txt") is True
    assert connector.is_public_page("pages/pricing-1.txt") is True
    assert connector.is_public_page("acme/profile.md") is False
