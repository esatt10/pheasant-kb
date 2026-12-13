"""What a GTM catalog's research is doing, and stopping it (`pheasant_gtm.catalog_activity`).

On prod a person could not tell whether GTM was running or how far along it
was (2026-12-13): the only sign was a sync's one progress line, gone when the
sync ended and absent while the research service worked. Every running company
now records its stage, step, pages and searches; one reading answers "how far
along" on HTTP and MCP alike; and a stop skips what waits and ends what runs at
its next step with its checkpoint kept.
"""
# ruff: noqa: E402

from __future__ import annotations

import json

import pytest

pytest.importorskip("pheasant_gtm")

from fastapi.testclient import TestClient
from pheasant_gtm import catalog_activity
from pheasant_gtm import connector as gtm_connector

from pheasant.api.app import create_app
from pheasant.mcp_server.tools import PheasantTools
from pheasant.registry.source_registry import SourceRegistry

SITE = "https://acme.example/"
SOURCE = "acme-research"
PREFIX = f"/gtm/catalogs/{SOURCE}"
PAGE = (
    "<title>Acme</title>"
    '<script type="application/ld+json">{"@type": "Organization", "name": "Acme", '
    '"url": "https://acme.example/"}</script>'
    "<p>Acme provides analytics for warehouse operations.</p>"
)
COMPANIES = {"acme": "Acme", "acme-two": "Acme"}


def _region(monkeypatch, loaded_config, on_fetch=None):
    monkeypatch.setattr(loaded_config.sync.scheduler, "enabled", False)
    monkeypatch.setattr(loaded_config.sync.scheduler, "startup_sync", False)
    monkeypatch.setenv(gtm_connector.CATALOG_WORKERS, "1")
    fetches: list[str] = []

    def fetch(target, _robots, **_options):
        fetches.append(target)
        if on_fetch is not None:
            on_fetch(target)
        return target, "text/html", PAGE

    monkeypatch.setattr(gtm_connector, "fetch", fetch)
    from pheasant_gtm import runtime, worker

    monkeypatch.setattr(
        runtime,
        "_parse",
        lambda operation, payload: worker._dispatch({"operation": operation, **payload}),
    )
    tools = PheasantTools(loaded_config)
    client = TestClient(create_app(loaded_config), base_url="http://localhost:8765")
    client.__enter__()
    for company, name in COMPANIES.items():
        reply = client.post(
            "/gtm/collections",
            json={
                "name": SOURCE,
                "company_id": company,
                "sync_now": False,
                "target": {
                    "company": name,
                    "website": SITE,
                    "urls": [],
                    "search": False,
                    "acquisition": {"follow_links": False, "max_attempts": 1},
                },
            },
        )
        assert reply.status_code == 200, reply.text
    SourceRegistry(loaded_config, tools.state).adopt(SOURCE)
    return tools, client, fetches


def _mcp(client: TestClient, name: str, arguments: dict) -> dict:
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
                "clientInfo": {"name": "gtm-activity-test", "version": "1"},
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
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert reply.status_code == 200, reply.text
    result = reply.json()["result"]
    assert not result.get("isError"), result
    return result.get("structuredContent") or json.loads(result["content"][0]["text"])


def _standing(client: TestClient, company: str) -> str:
    companies = client.get(f"/gtm/collections/{SOURCE}").json()["companies"]
    return next(row for row in companies if row["company_id"] == company)["status"]


def test_a_running_pass_says_which_company_is_at_which_stage(monkeypatch, loaded_config):
    seen: list[dict] = []
    holder: dict = {}

    def watch(_url):
        seen.append(catalog_activity.activity(holder["tools"].state, SOURCE))

    tools, client, _ = _region(monkeypatch, loaded_config, watch)
    holder["tools"] = tools
    assert client.get(PREFIX + "/activity").json()["state"] == "waiting"

    tools.engine.sync_source(SOURCE, "incremental")

    # While a company read its pages, the reading said so.
    during = seen[0]
    assert during["running"] and during["state"] == "running"
    assert during["counts"]["total"] == 2 and during["counts"]["running"] == 1
    running = during["companies"][0]
    assert running["company_id"] == "acme"
    assert running["stage_label"] and running["runner"] == "sync"
    assert during["waiting_companies"] == ["acme-two"]
    # The second company's reading counts the first as done.
    later = next(reading for reading in seen if reading["companies"][0]["company_id"] != "acme")
    assert later["counts"]["done"] == 1 and later["counts"]["total"] == 2

    after = client.get(PREFIX + "/activity").json()
    assert after["state"] == "idle" and not after["running"]
    assert after["counts"]["done"] == 2 and after["counts"]["published"] == 2
    assert after["pass"]["ended_at"] is not None and after["pass"]["elapsed_seconds"] >= 0
    finished = {entry["company_id"]: entry for entry in after["finished"]}
    assert set(finished) == set(COMPANIES)
    assert all(entry["page_attempts"] >= 1 for entry in finished.values())
    assert after["last_activity"]["company_id"] in COMPANIES


def test_a_stop_ends_the_running_company_and_skips_the_waiting_one(monkeypatch, loaded_config):
    holder: dict = {}

    def stop_once(_url):
        if not holder.get("stopped"):
            holder["stopped"] = catalog_activity.stop(holder["tools"].state, SOURCE, "tester")

    tools, client, fetches = _region(monkeypatch, loaded_config, stop_once)
    holder["tools"] = tools

    tools.engine.sync_source(SOURCE, "incremental")

    assert holder["stopped"]["stopping"] == ["acme"]
    assert holder["stopped"]["skipped"] == ["acme-two"]
    # The waiting company was never read, and the running one ended at its next step.
    assert all("acme" in url for url in fetches) and len(fetches) == 1
    after = client.get(PREFIX + "/activity").json()
    assert after["state"] == "idle" and after["pass"]["stopped"]
    assert after["counts"]["stopped"] == 1 and after["counts"]["waiting"] == 0
    assert _standing(client, "acme") == "stopped"
    # It kept its checkpoint, so asking for it again resumes it.
    row = tools.state.rows(
        "SELECT state_json FROM gtm_catalog_companies WHERE source_id=? AND company_id=?",
        (SOURCE, "acme"),
    )[0]
    assert "pending" in json.loads(row["state_json"])

    # A later refresh starts a new pass, unstopped, and finishes both.
    for company in COMPANIES:
        reply = client.post(f"{PREFIX}/companies/{company}/sync")
        assert reply.status_code == 200, reply.text
    holder["stopped"] = True  # no second stop
    tools.engine.sync_source(SOURCE, "incremental")
    again = client.get(PREFIX + "/activity").json()
    assert not again["pass"]["stopped"]
    assert again["counts"]["published"] + again["counts"]["unchanged"] == 2
    assert _standing(client, "acme") != "stopped"


def test_http_and_mcp_read_and_stop_the_same_way(monkeypatch, loaded_config):
    tools, client, _ = _region(monkeypatch, loaded_config)
    kb = loaded_config.knowledge_base_id
    http = client.get(PREFIX + "/activity").json()
    mcp = _mcp(client, "get_gtm_catalog_activity", {"knowledge_base": kb, "source_name": SOURCE})
    for payload in (http, mcp):
        payload.pop("read_at")
    assert http == mcp and http["state"] == "waiting" and http["counts"]["waiting"] == 2

    stopped = _mcp(
        client, "stop_gtm_catalog_research", {"knowledge_base": kb, "source_name": SOURCE}
    )
    assert stopped["skipped"] == sorted(COMPANIES) and stopped["stopping"] == []
    assert stopped["activity"]["state"] == "idle"
    # Nothing waits, so a sync researches nobody.
    assert client.post(PREFIX + "/stop").json()["skipped"] == []

    missing = client.get("/gtm/catalogs/not-a-catalog/activity")
    assert missing.status_code == 404


def test_a_company_whose_process_died_is_not_shown_as_running(loaded_config):
    tools = PheasantTools(loaded_config)
    state = tools.state
    now = 1_000_000.0
    state.execute(
        "INSERT INTO gtm_catalog_activity(source_id,company_id,started_at,updated_at,runner,"
        "activity_json) VALUES(?,?,?,?,?,?)",
        (SOURCE, "ghost", now, now, "sync", json.dumps({"stage": "collect"})),
    )
    fresh = catalog_activity.activity(state, SOURCE, now=now + 60)
    assert fresh["running"] and fresh["companies"][0]["stage"] == "collect"
    gone = catalog_activity.activity(state, SOURCE, now=now + catalog_activity.STALE_SECONDS + 61)
    assert not gone["running"] and gone["state"] == "idle"
    # An announced publisher wait keeps it running past the usual window.
    waiting = {"stage": "collect", "next_step_at": now + 3600}
    state.execute(
        "UPDATE gtm_catalog_activity SET activity_json=? WHERE company_id='ghost'",
        (json.dumps(waiting),),
    )
    held = catalog_activity.activity(state, SOURCE, now=now + catalog_activity.STALE_SECONDS + 61)
    assert held["running"] and held["companies"][0]["waiting_until"] == now + 3600


def test_the_research_service_says_it_is_the_one_researching(monkeypatch, loaded_config):
    from concurrent.futures import ThreadPoolExecutor

    from pheasant_gtm import research_service

    monkeypatch.setenv(research_service.MODE_ENV, "service")
    monkeypatch.setattr(research_service, "SETTLE_SECONDS", 0.0)
    seen: list[dict] = []
    holder: dict = {}

    def watch(_url):
        seen.append(catalog_activity.activity(holder["tools"].state, SOURCE))

    tools, client, _ = _region(monkeypatch, loaded_config, watch)
    holder["tools"] = tools
    service = research_service.ResearchService(tools.engine, workers=1)
    service._pool = ThreadPoolExecutor(1)
    for _ in range(12):
        busy = service.step()
        for future in list(service._running.values()):
            future.result(timeout=120)
        if not busy and not service._running and not service._ready:
            break
    assert seen and seen[0]["running"]
    assert seen[0]["companies"][0]["runner"] == "research service"
    assert client.get(PREFIX + "/activity").json()["counts"]["done"] == 2
