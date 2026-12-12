"""Catalog research beside the writer (`pheasant_gtm.research_service`).

Seventeen company refreshes held prod's one indexer for sixteen minutes while
every other source's sync waited (2026-12-09). With the service on, a catalog
sync only indexes what is ready, research runs in the indexer's process in
parallel, and each finished company asks for the short sync that indexes it.
"""
# ruff: noqa: E402

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

pytest.importorskip("pheasant_gtm")

from fastapi.testclient import TestClient
from pheasant_gtm import connector as gtm_connector
from pheasant_gtm import plugin, research_service

from pheasant.api.app import create_app
from pheasant.mcp_server.tools import PheasantTools
from pheasant.registry.source_registry import SourceRegistry

SITE = "https://acme.example/"
SOURCE = "acme-research"
PREFIX = f"/gtm/catalogs/{SOURCE}"
PAGE = (
    "<title>Acme</title>"
    '<script type="application/ld+json">{"@type": "Organization", "name": "Acme", '
    '"url": "https://acme.example/", "address": {"@type": "PostalAddress", '
    '"addressLocality": "Lafayette", "addressRegion": "IN"}}</script>'
    "<p>Acme provides analytics for warehouse operations.</p>"
)


def _region(monkeypatch, loaded_config, site: dict, companies=None):
    monkeypatch.setattr(loaded_config.sync.scheduler, "enabled", False)
    monkeypatch.setattr(loaded_config.sync.scheduler, "startup_sync", False)
    fetches: list[str] = []

    def fetch(target, _robots, **_options):
        fetches.append(target)
        return target, "text/html", site["page"]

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
    for company, name in (companies or {"acme": "Acme"}).items():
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


def _standing(client: TestClient, company: str) -> dict:
    companies = client.get(f"/gtm/collections/{SOURCE}").json()["companies"]
    return next(row for row in companies if row["company_id"] == company)


def _drive(service: research_service.ResearchService, rounds: int = 12) -> None:
    """Run rounds until nothing is running or waiting to be indexed."""

    for _ in range(rounds):
        busy = service.step()
        for future in list(service._running.values()):
            future.result(timeout=120)
        if not busy and not service._running and not service._ready:
            return
    raise AssertionError("the research service did not settle")


@pytest.fixture
def service_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(research_service.MODE_ENV, "service")
    monkeypatch.setattr(research_service, "SETTLE_SECONDS", 0.0)


def _service(engine, workers: int = 2) -> research_service.ResearchService:
    service = research_service.ResearchService(engine, workers=workers)
    service._pool = ThreadPoolExecutor(workers)
    return service


def test_a_catalog_sync_indexes_what_the_service_researched(
    monkeypatch, loaded_config, service_mode
):
    tools, client, fetches = _region(
        monkeypatch, loaded_config, {"page": PAGE}, {"acme": "Acme", "acme-two": "Acme"}
    )
    service = _service(tools.engine)
    try:
        # The writer's pass collects nothing and publishes nothing.
        tools.engine.sync_source(SOURCE, "incremental")
        assert fetches == []
        assert not _standing(client, "acme")["published"]

        # Both due companies go to the pool in one round, side by side.
        service.step()
        assert {company for _, company in service._running} == {"acme", "acme-two"}
        for future in service._running.values():
            future.result(timeout=120)
        waiting = _standing(client, "acme")
        assert waiting["publication_pending"] and not waiting["published"]
        assert client.get(f"{PREFIX}/companies/acme").status_code == 404
        _drive(service)
        assert fetches
        for company in ("acme", "acme-two"):
            assert _standing(client, company)["published"]
            body = client.get(f"{PREFIX}/companies/{company}").json()
            assert body["fields"]["city"]["value"] == "Lafayette"
            assert not body["publication_pending"]

        # A refresh is a request the service answers, not a queued sync.
        fetches.clear()
        reply = client.post(f"{PREFIX}/companies/acme/sync")
        assert reply.status_code == 200, reply.text
        assert reply.json()["sync"] == {"status": "researching", "by": "research_service"}
        assert _standing(client, "acme")["refresh_requested"]
        _drive(service)
        assert fetches and not _standing(client, "acme")["refresh_requested"]
    finally:
        service.stop()
        client.__exit__(None, None, None)


def test_a_restarted_service_indexes_completed_research(monkeypatch, loaded_config, service_mode):
    tools, client, fetches = _region(monkeypatch, loaded_config, {"page": PAGE}, {"acme": "Acme"})
    service = _service(tools.engine)
    try:
        service.step()
        for future in list(service._running.values()):
            future.result(timeout=120)
        assert fetches
        assert client.get(f"{PREFIX}/companies/acme").status_code == 404
    finally:
        service.stop()

    restarted = _service(tools.engine)
    try:
        fetches.clear()
        _drive(restarted)
        assert not fetches
        assert client.get(f"{PREFIX}/companies/acme").status_code == 200
    finally:
        restarted.stop()
        client.__exit__(None, None, None)


def test_an_index_pass_recovers_publisher_links_from_the_saved_archive(
    monkeypatch, loaded_config, service_mode
):
    tools, client, fetches = _region(monkeypatch, loaded_config, {"page": PAGE})
    service = _service(tools.engine)
    try:
        _drive(service)
        [row] = tools.state.rows(
            "SELECT state_json FROM gtm_catalog_companies WHERE source_id=? AND company_id=?",
            (SOURCE, "acme"),
        )
        record = json.loads(row["state_json"])
        # Old snapshots record confirmed site roots and discovery feeds even
        # when there is no admitted page body to put under pages/.
        feed = SITE + "warehouse-discovery-feed/"
        rejected = "https://unrelated.example/company-feed/"
        record["snapshot"]["profile"]["source_outcomes"].extend(
            [
                {"url": feed, "attributed": True, "quarantined": False},
                {"url": rejected, "attributed": True, "quarantined": True},
            ]
        )
        tools.state.execute(
            "UPDATE gtm_catalog_companies SET state_json=? WHERE source_id=? AND company_id=?",
            (json.dumps(record), SOURCE, "acme"),
        )

        fetches.clear()
        report = tools.engine.sync_source(SOURCE, "incremental")
        assert report.indexed_artifacts == 1
        assert not fetches
        path = "acme/research-links.md"
        tree = client.get("/documents/tree", params={"path": "acme", "source_name": SOURCE}).json()
        assert any(file["path"] == path for file in tree["files"])
        document = client.get(
            "/documents/content", params={"path": path, "source_name": SOURCE}
        ).json()
        assert f"<{feed}>" in document["content"] and rejected not in document["content"]
        assert "no page text" in document["content"]
        results = tools.search_context(
            loaded_config.knowledge_base_id,
            "warehouse discovery feed",
            source_name=SOURCE,
            mode="text",
        )
        assert path in json.dumps(results)
        assert tools.engine.sync_source(SOURCE, "incremental").indexed_artifacts == 0
    finally:
        service.stop()
        client.__exit__(None, None, None)


def test_a_refresh_whose_pages_read_the_same_reindexes_none_of_them(
    monkeypatch, loaded_config, service_mode
):
    # Prod pre.10: a page's revision was its HTML's digest, which moves on
    # every fetch (a nonce, a cache-busting query string), so each refresh
    # re-indexed every page of every company -- 408 and 452 per catalog sync.
    site = {"page": PAGE.replace("<p>", '<script nonce="first"></script><p>')}
    tools, client, _ = _region(monkeypatch, loaded_config, site)
    service = _service(tools.engine)

    def pages():
        return {
            row["relative_path"]: row["sha256"]
            for row in tools.state.rows(
                "SELECT relative_path, sha256 FROM artifacts "
                "WHERE source_id=? AND relative_path LIKE 'acme/pages/%'",
                (SOURCE,),
            )
        }

    try:
        _drive(service)
        before = pages()
        assert before
        path = next(iter(before))
        snapshot = client.get("/documents/page", params={"path": path, "source_name": SOURCE})
        assert snapshot.status_code == 200 and b'nonce="first"' in snapshot.content

        site["page"] = PAGE.replace("<p>", '<script nonce="second"></script><p>')
        assert client.post(f"{PREFIX}/companies/acme/sync").status_code == 200
        _drive(service)
        assert pages() == before
        # The viewer still shows the HTML the indexed text was read from.
        again = client.get("/documents/page", params={"path": path, "source_name": SOURCE})
        assert again.status_code == 200 and b"<p>Acme provides" in again.content

        # Changed words are a new revision.
        site["page"] = PAGE.replace("warehouse", "port")
        assert client.post(f"{PREFIX}/companies/acme/sync").status_code == 200
        _drive(service)
        assert pages() != before
    finally:
        service.stop()
        client.__exit__(None, None, None)


def test_one_process_per_knowledge_base_researches(monkeypatch, loaded_config, service_mode):
    tools, client, _ = _region(monkeypatch, loaded_config, {"page": PAGE})
    first, second = _service(tools.engine), _service(tools.engine)
    try:
        assert first._held()
        assert not second._held()
        assert second.step() is False and not second._running
        first.stop()
        # Released on stop, so a standby takes over without waiting it out.
        assert second._held()
    finally:
        second.stop()
        client.__exit__(None, None, None)


def test_a_waiting_sync_is_not_asked_for_again(monkeypatch, loaded_config, service_mode):
    from pheasant.sync import request_ledger
    from pheasant.sync.queue import IndexTask

    tools, client, _ = _region(monkeypatch, loaded_config, {"page": PAGE})
    published: list = []

    class Queue:
        def publish(self, task):
            published.append(task)
            request_ledger.record(tools.state, task)

        def close(self):
            pass

    monkeypatch.setattr("pheasant.sync.queue.queue_from_config", lambda *_: Queue())
    try:
        research_service._publish_sync(tools.engine, SOURCE)
        research_service._publish_sync(tools.engine, SOURCE)
        # The first is still waiting and will list what is ready when claimed.
        assert len(published) == 1
        task_id = published[0].id
        assert task_id == research_service._sync_task_id(tools.engine.config, SOURCE)

        # Claimed, it may have listed the catalog already: ask again.
        claimed = IndexTask(id=task_id, source_id=SOURCE, mode="incremental", payload={})
        claimed.payload[request_ledger.PAYLOAD_KEY] = published[0].payload["request_id"]
        assert not research_service._sync_running(tools.engine, SOURCE)
        assert request_ledger.admit(tools.state, claimed, "indexer").verdict == "run"
        # Claimed is running: the service holds its next sync until it ends.
        assert research_service._sync_running(tools.engine, SOURCE)
        research_service._publish_sync(tools.engine, SOURCE)
        assert len(published) == 2
        request_ledger.close(tools.state, published[0].payload["request_id"], "finished")
        assert not research_service._sync_running(tools.engine, "other-catalog")

        # Another source's waiting sync is no reason to skip this one.
        research_service._publish_sync(tools.engine, "other-catalog")
        assert len(published) == 3
    finally:
        client.__exit__(None, None, None)


def test_off_by_default_and_only_where_state_is_written(monkeypatch, loaded_config):
    monkeypatch.delenv(research_service.MODE_ENV, raising=False)
    assert not research_service.handles("incremental")
    context = SimpleNamespace(engine=None, indexes_locally=True)
    assert plugin.background(context) is None

    monkeypatch.setenv(research_service.MODE_ENV, "service")
    assert research_service.handles("incremental")
    # A full or repair sync asks the service too (see the full-sync test).
    assert research_service.handles("full") and research_service.handles("repair")
    assert plugin.background(SimpleNamespace(engine=None, indexes_locally=False)) is None


def test_a_full_sync_asks_the_service_to_research_everyone_and_returns_the_writer(
    monkeypatch, loaded_config, service_mode
):
    tools, client, fetches = _region(
        monkeypatch, loaded_config, {"page": PAGE}, {"acme": "Acme", "acme-two": "Acme"}
    )
    service = _service(tools.engine)
    try:
        _drive(service)
        assert all(_standing(client, c)["published"] for c in ("acme", "acme-two"))
        fetches.clear()

        # Used to research all seventeen inline and hold the writer for it.
        result = tools.engine.sync_source(SOURCE, "full")
        assert fetches == [], "the writer's pass collects nothing"
        assert result.details["gtm_catalog"]["attempted"] == 0
        assert all(_standing(client, c)["refresh_requested"] for c in ("acme", "acme-two"))
        assert all(_standing(client, c)["published"] for c in ("acme", "acme-two"))

        _drive(service)
        assert fetches
        assert not any(_standing(client, c)["refresh_requested"] for c in ("acme", "acme-two"))
    finally:
        service.stop()
        client.__exit__(None, None, None)


def test_a_ready_catalog_gives_way_to_other_sources_syncs(monkeypatch, loaded_config):
    service = research_service.ResearchService(SimpleNamespace(state=None), workers=1)
    published: list[str] = []
    others = {"busy": True}
    clock = {"now": 1000.0}
    monkeypatch.setattr(research_service, "SETTLE_SECONDS", 0.0)
    monkeypatch.setattr(research_service, "BUSY_RECHECK_SECONDS", 0.0)
    monkeypatch.setattr(research_service.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(research_service, "_others_waiting", lambda _engine: others["busy"])
    monkeypatch.setattr(
        research_service, "_publish_sync", lambda _engine, name: published.append(name)
    )
    service._ready[SOURCE] = clock["now"]

    # Another source is syncing or queued: the catalog's sync is held.
    service._flush()
    assert published == [] and SOURCE in service._ready

    # Once nothing else waits, it is asked for at once.
    others["busy"] = False
    clock["now"] += 30
    service._flush()
    assert published == [SOURCE] and not service._ready and not service._holding

    # A catalog held for YIELD_SECONDS asks anyway and waits its turn in line.
    others["busy"] = True
    service._ready[SOURCE] = clock["now"]
    service._flush()
    clock["now"] += research_service.YIELD_SECONDS
    service._flush()
    assert published == [SOURCE, SOURCE]


def test_a_catalog_sync_is_not_queued_behind_its_own_running_one(monkeypatch, loaded_config):
    """Queued while its last sync runs, a catalog's next sync would be claimed
    ahead of every other source's sync published after it (prod pre.10)."""

    service = research_service.ResearchService(SimpleNamespace(state=None), workers=1)
    published: list[str] = []
    running = {SOURCE: True}
    others = {"busy": False}
    clock = {"now": 1000.0}
    monkeypatch.setattr(research_service, "SETTLE_SECONDS", 0.0)
    monkeypatch.setattr(research_service, "BUSY_RECHECK_SECONDS", 0.0)
    monkeypatch.setattr(research_service.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(research_service, "_others_waiting", lambda _engine: others["busy"])
    monkeypatch.setattr(
        research_service, "_sync_running", lambda _engine, name: running.get(name, False)
    )
    monkeypatch.setattr(
        research_service, "_publish_sync", lambda _engine, name: published.append(name)
    )
    service._ready[SOURCE] = clock["now"]

    service._flush()
    assert published == [] and SOURCE in service._ready

    # It ends while another source's sync waits: that one goes first.
    running[SOURCE] = False
    others["busy"] = True
    clock["now"] += 60
    service._flush()
    assert published == []

    others["busy"] = False
    clock["now"] += 60
    service._flush()
    assert published == [SOURCE]

    # A run that never ends (a claim left by a dead indexer) holds it no longer
    # than YIELD_SECONDS.
    running[SOURCE] = True
    service._ready[SOURCE] = clock["now"]
    service._flush()
    clock["now"] += research_service.YIELD_SECONDS
    service._flush()
    assert published == [SOURCE, SOURCE]


def test_other_sources_are_read_as_the_scheduler_reads_them(monkeypatch, loaded_config):
    from pheasant.sync import pipeline

    seen = {}

    def busy(_state, _queue, exclude):
        seen["exclude"] = exclude
        return True

    monkeypatch.setattr(pipeline, "content_busy", busy)
    catalogs = [SimpleNamespace(name=SOURCE)]
    monkeypatch.setattr(research_service, "catalog_sources", lambda _state: catalogs)
    monkeypatch.setattr("pheasant.sync.queue.queue_from_config", lambda *_: None)
    engine = SimpleNamespace(state=object(), config=object())
    assert research_service._others_waiting(engine) is True
    # Catalogs never wait on each other, or two would hold each other forever.
    assert seen["exclude"] == {SOURCE}

    monkeypatch.setattr(research_service, "catalog_sources", lambda _state: 1 / 0)
    assert research_service._others_waiting(engine) is False  # unknown is idle
