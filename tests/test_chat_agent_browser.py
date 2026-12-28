from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pheasant.api.app import create_app
from pheasant.persistence import prepared as store
from pheasant.services import agent_settings, assistant, prepared
from tests.fake_realtime import serve, stop
from tests.test_findings_browser import SIZES, _fits
from tests.test_receipt_browser import browser  # noqa: F401

playwright_expect = pytest.importorskip("playwright.sync_api").expect
BUNDLE = Path(os.environ.get("PHEASANT_UI_DIST") or "missing")


@pytest.fixture()
def region(loaded_config: Any) -> Iterator[dict[str, Any]]:
    if not list(BUNDLE.glob("assets/ScheduledPage*.js")):
        pytest.skip("build the UI first")
    loaded_config.agents = replace(loaded_config.agents, enabled=True)
    loaded_config.sync.scheduler.enabled = False
    app = create_app(loaded_config)
    server, serving, url = serve(app)
    try:
        yield {"url": url, "services": app.state.services}
    finally:
        stop(server, serving)


@pytest.mark.parametrize("size", SIZES)
def test_switching_on_counts_for_a_day_before_it_may_run(browser, region, size):  # noqa: F811
    services = region["services"]
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(f"{region['url']}/agent?view=settings")
    page.wait_for_url("**/schedules?view=agent")
    assert page.get_by_role("button", name="Let it run").count() == 0
    page.get_by_role("button", name="Start one day of counting").click()
    start = page.get_by_role("button", name="Let it run")
    start.wait_for()
    assert start.is_disabled()
    limit = page.get_by_label("Dollars for one prepared item")
    limit.fill("0.1")
    with page.expect_response(
        lambda sent: sent.url.endswith("/agent/settings") and sent.request.method == "PUT"
    ) as saved:
        page.get_by_role("button", name="Save limits").click()
    assert saved.value.status == 200
    assert agent_settings.rules(services).item_limit == 0.1
    page.evaluate("() => document.querySelector('h1').scrollIntoView()")
    _fits(page, "agent-settings", size)

    early = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    agent_settings._store(services, {"counting_since": early}, "ana")
    page.reload()
    page.get_by_role("button", name="Let it run").click()
    page.get_by_role("heading", name="For everyone: running").wait_for()
    assert agent_settings.describe(services)["mode"] == "running"
    page.close()


ASK = "Every weekday at 8, tell me what changed in the restart notes"
SAID = (
    "It restarts at **05:30** [1].\n\n| Day | Time |\n|---|---|\n| Mon | 05:30 |\n\n"
    '```yaml\nrestart: "05:30"\n```'
)


@pytest.mark.parametrize("size", SIZES)
def test_a_person_talks_to_the_agent(browser, region, monkeypatch, size):  # noqa: F811
    services = region["services"]
    services.config.agents = replace(services.config.agents, schedules_enabled=True)
    monkeypatch.setattr(prepared, "_installed", lambda: True)
    monkeypatch.setattr(prepared, "held_back", lambda *_a: False)
    real = assistant.answer
    monkeypatch.setattr(assistant, "answer", lambda *a, **k: {**real(*a, **k), "answer": SAID})
    agent_settings._store(services, {"mode": "running"}, "ana")
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(f"{region['url']}/agent?say=status")
    box = page.get_by_label("Ask a question")
    playwright_expect(box).to_have_value("status")
    assert page.url.rstrip("/") == region["url"].rstrip("/")

    def say(text: str) -> Any:
        box.fill(text)
        box.press("Enter")
        return page.locator(f'[data-turn="{text}"]').last

    say("turn on").get_by_text("watching what changes").wait_for()
    said = say("When does it restart?")
    said.get_by_role("cell", name="05:30").wait_for()
    assert said.locator("pre code").count() == 1
    card = say(ASK)
    card.get_by_text("Every weekday at 8:00 AM").first.wait_for()
    _fits(page, "agent-talk", size)
    card.get_by_role("button", name="Save", exact=True).click()
    card.get_by_text("Saved. It starts by itself").wait_for()
    assert card.get_by_role("button", name="Save", exact=True).count() == 0
    tasks = say("Show my tasks")
    tasks.get_by_text("what changed in the restart notes", exact=False).first.wait_for()

    wanted = prepared.Prepared(
        "anonymous", "finding_look", "f-1", "1", "A page changed", "Look at it", "You use it"
    )
    prepared.put(services, wanted, store.READY)
    ready = say("What's ready?")
    ready.get_by_text("A page changed").first.wait_for()
    _fits(page, "agent-ready", size)
    ready.get_by_role("button", name="Not useful").click()
    ready.get_by_text("Closed as not useful: A page changed").wait_for()
    spent = say("status").get_by_text("Spent this week")
    spent.wait_for()
    page.wait_for_timeout(300)
    shown = page.locator(".chat__scroll").bounding_box()
    at = spent.bounding_box()
    assert at["y"] + at["height"] <= shown["y"] + shown["height"], "the newest reply is in view"
    _fits(page, "agent-status", size)
    page.reload()
    page.get_by_label("Ask a question").wait_for()
    assert page.locator('[data-turn="status"]').count() == 0
    page.close()


def _seen(page: Any, name: str, size: tuple[int, int]) -> None:
    page.wait_for_timeout(250)
    _fits(page, name, size)


@pytest.mark.parametrize("size", SIZES)
def test_a_knowledge_base_is_made_and_archived_from_the_chat(browser, region, size):  # noqa: F811
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(region["url"])
    page.get_by_role("button", name="Show my knowledge bases").wait_for()
    _seen(page, "chat-open", size)
    box = page.get_by_label("Ask a question")

    def say(text: str) -> Any:
        box.fill(text)
        box.press("Enter")
        return page.locator(f'[data-turn="{text}"]').last

    made = say("Create a knowledge base called Q3 launch")
    made.get_by_role("button", name="Create", exact=False).first.wait_for()
    _seen(page, "chat-create-kb", size)
    made.locator(".fixcard .btn--primary").click()
    made.get_by_text("Q3 launch is ready.").wait_for()
    say("Show my knowledge bases").get_by_text("Q3 launch").first.wait_for()
    gone = say("Archive Q3 launch")
    gone.locator(".fixcard__actions .btn").first.click()
    gone.get_by_text("Q3 launch is archived.").wait_for()
    gone.get_by_role("button", name="Undo").click()
    back = page.locator('[data-turn="Restore the knowledge base Q3 launch"]')
    back.locator(".fixcard__actions .btn").first.click()
    back.get_by_text("Done.", exact=False).or_(
        back.get_by_text("Q3 launch is", exact=False)
    ).first.wait_for()
    plain = say("What can you do?")
    plain.get_by_text("Fix a wrong answer").wait_for()
    plain.get_by_role("button", name="Ask it as a question instead").click()
    page.locator('[data-turn="What can you do?"]').nth(1).locator(".msg__answer").wait_for()
    page.close()
