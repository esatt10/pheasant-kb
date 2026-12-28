from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from pheasant.api.app import create_app
from pheasant.artifacts.formation import run_candidate_rules
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import artifact_outbox
from pheasant.services import artifact_records, proposals
from pheasant.services.errors import ProposalDecided, ProposalNotFound
from tests.fake_realtime import serve, stop
from tests.test_memory_formation import _ask, _config
from tests.test_receipt_browser import DIST, browser  # noqa: F401

SIZES = [(320, 640), (390, 844), (1440, 900)]


@pytest.fixture()
def region(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    config, path = _config(tmp_path, min_observations=2, min_sessions=2)
    deploy = tmp_path / "ws" / "docs" / "deploy"
    deploy.mkdir(parents=True)
    for name, text in (
        ("rollout", "# Rollout\n\nThe pheasant-flock service coordinates every rollout.\n"),
        ("canary", "# Canary\n\nCanary steps are driven by the pheasant-flock service.\n"),
    ):
        (deploy / f"{name}.md").write_text(text, encoding="utf-8")
    app = create_app(config, config_path=str(path))
    engine = app.state.engine
    engine.sync_source("docs", "full")
    for index, session in enumerate(("s1", "s2")):
        _ask(engine, session, "router rollout", start=index * 10, hits=["deploy/rollout.md"])
        _ask(engine, session, "router canary", start=index * 10 + 1, hits=["deploy/canary.md"])
    run_candidate_rules(engine)
    return app


def _alias(app: Any) -> str:
    listed = proposals.list_proposals(app.state.services, rule_id="alias-cooccurrence-v1")
    return listed["candidates"][0]["id"]


def test_accepting_writes_a_record_searches_can_use_once(region: Any) -> None:
    services, chosen = region.state.services, _alias(region)
    accepted = proposals.accept(services, chosen, channel="ui")
    records = artifact_records.list_records(services)["records"]
    assert accepted["record_id"] in [record["record_id"] for record in records]
    row = services.state.get_memory_candidate(chosen)
    assert (row["status"], row["record_id"]) == ("admitted", accepted["record_id"])
    with pytest.raises(ProposalDecided, match="already accepted"):
        proposals.accept(services, chosen)
    assert proposals.reject(services, chosen)["rejected"] is False


def test_two_people_accepting_at_once_make_one_record(region: Any) -> None:
    services, chosen = region.state.services, _alias(region)
    together, outcomes = threading.Barrier(2), []

    def press() -> None:
        together.wait()
        try:
            outcomes.append(proposals.accept(services, chosen)["record_id"])
        except ProposalDecided:
            outcomes.append(None)

    pressed = [threading.Thread(target=press) for _ in range(2)]
    for thread in pressed:
        thread.start()
    for thread in pressed:
        thread.join()
    assert len([outcome for outcome in outcomes if outcome]) == 1, outcomes


def test_a_record_that_could_not_be_written_leaves_the_proposal_waiting(
    region: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    services, chosen = region.state.services, _alias(region)

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("read-only file system")

    with monkeypatch.context() as patched:
        patched.setattr(artifact_records, "write", refuse)
        with pytest.raises(OSError):
            proposals.accept(services, chosen)
    assert services.state.get_memory_candidate(chosen)["status"] == "pending"
    assert proposals.accept(services, chosen)["record_id"]


def test_a_server_that_does_not_index_hands_the_record_to_the_indexer(
    region: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    services, chosen = region.state.services, _alias(region)
    handed: list[tuple[Any, ...]] = []
    monkeypatch.setattr(artifact_records, "indexer_writes", lambda *_: True)
    monkeypatch.setattr(artifact_outbox, "enqueue", lambda *args: handed.append(args))
    monkeypatch.setattr("pheasant.services.artifact_dispatch._wake_projection", lambda *_args: None)
    accepted = proposals.accept(services, chosen)
    assert len(handed) == 1 and accepted["record_id"] in handed[0][2]
    assert artifact_records.list_records(services)["records"] == []


def test_another_knowledge_base_sees_none_of_these(
    region: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    services, chosen = region.state.services, _alias(region)
    monkeypatch.setattr(type(services), "knowledge_base", lambda self, name=None: "elsewhere")
    listed = proposals.list_proposals(services)
    assert (listed["candidates"], listed["counts"]) == ([], {})
    for act in (proposals.evidence, proposals.accept, proposals.reject):
        with pytest.raises(ProposalNotFound):
            act(services, chosen)


def test_the_api_and_agents_give_one_answer(region: Any) -> None:
    from fastapi.testclient import TestClient

    tools = PheasantTools(region.state.engine.config)
    with TestClient(region) as client:
        over_http = client.get("/artifacts/candidates").json()
        assert over_http == tools.list_memory_candidates("kb")
        missing = client.post("/artifacts/candidates/nope/promote")
        with pytest.raises(ProposalNotFound) as refused:
            tools.promote_memory_candidate("kb", "nope")
    assert missing.status_code == 404
    assert str(refused.value) in missing.text


def _fits(page: Any) -> None:
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, wide


@pytest.mark.parametrize("size", SIZES)
def test_a_person_reviews_what_pheasant_noticed(
    browser: Any,  # noqa: F811
    region: Any,
    size: tuple[int, int],
) -> None:
    import os

    services = region.state.services
    waiting = len(proposals.list_proposals(services)["candidates"])
    server, serving, url = serve(region)
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.set_default_timeout(15000)
    try:
        page.goto(f"{url}/artifacts")
        page.get_by_role("tab", name=f"Proposed records ({waiting})").click()
        item = page.locator("[data-proposal]", has_text="“router” means “pheasant-flock”")
        item.get_by_text("Asked 4 times in 2 sessions").wait_for()
        item.get_by_role("button", name="Show the questions").click()
        item.get_by_text("router canary").first.wait_for()
        _fits(page)
        if shots := os.environ.get("PHEASANT_SCREENSHOT_DIR"):
            page.screenshot(path=f"{shots}/proposals-{size[0]}.png", full_page=True)
        item.get_by_role("button", name="Accept").click()
        page.get_by_role("tab", name=f"Proposed records ({waiting - 1})").wait_for()
        assert services.state.memory_candidate_counts()["admitted"] == 1

        other = page.locator("[data-proposal]").first
        other.get_by_role("button", name="Reject").click()
        other.get_by_text("never propose this again").wait_for()
        _fits(page)
        other.get_by_role("button", name="Cancel").click()
        assert "rejected" not in services.state.memory_candidate_counts()
        other.get_by_role("button", name="Reject").click()
        other.get_by_role("button", name="Reject for good").click()
        page.get_by_role("radio", name="Rejected (1)").or_(
            page.get_by_role("button", name="Rejected (1)")
        ).first.click()
        page.get_by_text("Decided by").first.wait_for()

        if size[0] < 600:
            page.get_by_role("button", name="More").click()
        for name, path in (("Quality", "/evaluation"), ("Tuning", "/tuning")):
            if size[0] < 600 and not page.get_by_role("link", name=name, exact=True).count():
                page.get_by_role("button", name="More").click()
            page.get_by_role("link", name=name, exact=True).click()
            page.wait_for_url(f"**{path}")
            _fits(page)
    finally:
        page.close()
        stop(server, serving)
