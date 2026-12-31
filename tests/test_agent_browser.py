from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from pheasant.api.app import create_app
from pheasant.persistence import run_store
from pheasant.persistence import schedules as store
from pheasant.services import (
    agent_settings,
    assistant,
    prepared,
    run_engine,
    schedule_runs,
)
from tests.drafting import seed
from tests.fake_realtime import serve, stop
from tests.test_findings_browser import SIZES, _fits
from tests.test_receipt_browser import DIST, browser  # noqa: F401

ASK = "Every Monday at 8, tell me when the filewatch daemon restarts"


@pytest.fixture()
def region(loaded_config: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    monkeypatch.setattr(prepared, "_installed", lambda: True)
    monkeypatch.setattr(prepared, "held_back", lambda *_a: False)
    loaded_config.agents = replace(loaded_config.agents, enabled=True, schedules_enabled=True)
    loaded_config.sync.scheduler.enabled = False

    def answer(_context: Any, request: Any) -> dict[str, Any]:
        return {
            "answer": "It restarts **nightly** at 03:00 UTC [1].",
            "citations": [
                {
                    "index": 1,
                    "source_id": "architecture-notes",
                    "relative_path": "restarts.md",
                    "title": "Restarts",
                }
            ],
        }

    monkeypatch.setattr(assistant, "answer", answer)
    seed(loaded_config)
    app = create_app(loaded_config)
    services = app.state.services
    services.engine.sync_source("architecture-notes", "full")
    agent_settings._store(services, {"mode": run_store.RUNNING}, "ana")
    server, serving, url = serve(app)
    try:
        yield {"url": url, "services": services, "folder": loaded_config.sources[0].path}
    finally:
        stop(server, serving)


def _open(browser: Any, region: dict[str, Any], path: str, size: tuple[int, int]) -> Any:  # noqa: F811
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(f"{region['url']}{path}")
    return page


@pytest.mark.parametrize("size", SIZES)
def test_a_plain_ask_in_the_chat_is_checked_before_it_is_saved(browser, region, size):  # noqa: F811
    state = region["services"].state
    page = _open(browser, region, "/", size)
    box = page.locator(".composer textarea")
    box.fill(f"@agent {ASK}")
    box.press("Enter")
    card = page.locator(".taskcard")
    card.get_by_text("Tell me when the filewatch daemon restarts").wait_for()
    assert card.locator(".taskcard__next li").count() == 3
    assert "Every Monday at 8:00 AM" in card.inner_text()
    assert state.rows("SELECT id FROM schedules") == []
    _fits(page, "task-card", size)
    card.get_by_role("button", name="Save", exact=True).click()
    page.get_by_role("link", name="See it on Scheduled").click()
    task = page.locator(".tasks__item")
    task.wait_for()
    [held] = state.rows("SELECT id FROM schedules")

    state.execute(
        "UPDATE schedules SET next_at=? WHERE id=?",
        (store.stamp(datetime.now(UTC) - timedelta(days=9)), held["id"]),
    )
    schedule_runs.tick(region["services"])
    done = run_engine.Worker(region["services"], {"schedule": schedule_runs.run}).run_once()
    assert done == run_store.DONE
    page.reload()
    task.get_by_role("button", name="Results").click()
    page.get_by_text("nightly").first.wait_for()
    assert "late" in task.inner_text()
    _fits(page, "scheduled", size)

    task.get_by_role("button", name="Edit").click()
    page.get_by_label("At", exact=True).fill("09:30")
    page.get_by_role("button", name="Show the card").click()
    page.get_by_text("Every Monday at 9:30 AM").wait_for()
    page.get_by_role("button", name="Save", exact=True).click()
    task.get_by_role("button", name="Pause", exact=True).click()
    page.get_by_role("region", name="Paused").wait_for()
    task.get_by_role("button", name="Resume").click()
    page.get_by_role("region", name="Active").wait_for()
    task.get_by_role("button", name="Delete").click()
    page.get_by_role("button", name="Delete it and its results").click()
    page.get_by_text("You have no scheduled tasks yet.").wait_for()
    page.close()


def _an_item(services: Any) -> str:
    wanted = prepared.Prepared(
        "anonymous",
        "draft_fix",
        "d-1",
        "1",
        "Two lines in Vendor FAQ cite a policy that changed",
        "New wording from the changed pages, for you to check.",
        "the draft is yours, and it cites this page twice.",
        {
            "edits": [
                {"sentence": "s1", "before": "Kept for 90 days.", "text": "Kept for 30 days."},
                {"sentence": "s2", "before": "Asked by mail.", "text": "Asked in the portal."},
            ]
        },
        [{"source": "architecture-notes", "path": "restarts.md"}],
    )
    return prepared.put(services, wanted, "ready")["item"]


@pytest.mark.parametrize("size", SIZES)
def test_watches_shows_what_is_ready_and_pauses_in_one_tap(browser, region, size):  # noqa: F811
    services = region["services"]
    prepared.turn(services, True)
    item = _an_item(services)
    page = _open(browser, region, "/watches", size)
    row = page.locator(f"[data-item='{item}']")
    row.wait_for()
    assert "Why you: the draft is yours" in row.inner_text()
    assert row.get_by_role("button", name="Use both changes").is_visible()
    page.get_by_text("Stayed quiet").wait_for()
    row.get_by_role("button", name="See the pages").click()
    row.get_by_role("button", name="restarts.md").wait_for()
    _fits(page, "ready", size)
    for view in ("Questions", "Notices", "Ready for you (1)"):
        page.get_by_role("tab", name=view).click()
        assert page.get_by_role("button", name="Pause agent").is_visible(), view
    page.get_by_role("button", name="Pause agent").click()
    page.get_by_text("Paused for you. Nothing is running.").wait_for()
    row.get_by_role("button", name="Not useful").click()
    page.get_by_text("Nothing is ready for you right now.").wait_for()
    page.close()


@pytest.mark.parametrize("size", SIZES)
def test_a_document_says_what_uses_it(browser, region, size):  # noqa: F811
    from pheasant.services import briefs

    services = region["services"]
    asked = briefs.BriefRequest("When the filewatch daemon restarts nightly", session="s-1")
    found = briefs.build(services, asked)
    assert found["items"], found
    prepared.turn(services, True)
    item = _an_item(services)
    page = _open(browser, region, f"/watches?item={item}", size)
    row = page.locator(f"[data-item='{item}']")
    row.get_by_role("button", name="See the pages").click()
    row.get_by_role("button", name="restarts.md").click()
    if size[0] < 860:
        page.get_by_role("button", name="File details and actions").click()
    page.get_by_role("button", name="Used by").click()
    page.locator(".usedby li").first.wait_for()
    _fits(page, "used-by", size)
    page.close()


@pytest.mark.parametrize("size", [(320, 640), (390, 844), (1440, 900)])
def test_the_agent_tab_looks_things_up_and_its_input_bar_keeps_its_shape(browser, region, size):  # noqa: F811
    context = browser.new_context(
        viewport={"width": size[0], "height": size[1]}, has_touch=size[0] < 860
    )
    page = context.new_page()
    page.route(
        "**/assistant/voice?*",
        lambda route: route.fulfill(json={"available": True, "reason": None}),
    )
    page.route(
        "**/assistant/voice", lambda route: route.fulfill(json={"available": True, "reason": None})
    )
    page.goto(f"{region['url']}/agent")
    box = page.locator(".composer textarea")
    page.locator(".composer__mic-btn").wait_for()
    for name in (".composer__send", ".composer__mic-btn"):
        shape = page.locator(name).bounding_box()
        assert abs(shape["width"] - shape["height"]) < 1, (name, shape)
        assert shape["width"] >= (44 if size[0] < 860 else 24)
    bar = page.locator(".composer").bounding_box()
    assert bar["x"] >= 0 and bar["x"] + bar["width"] <= size[0]
    assert box.bounding_box()["width"] >= 150
    box.fill("What information is in each of my knowledge bases? I just want a quick summary")
    _shot(page, f"agent-composer-{size[0]}")
    box.press("Enter")
    said = page.locator(".talk__reply").last
    said.wait_for()
    assert "architecture-notes" in said.inner_text()
    assert "GET /" not in said.inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    _shot(page, f"agent-looks-{size[0]}")
    context.close()


def _shot(page: Any, name: str) -> None:
    if folder := os.environ.get("PHEASANT_SCREENSHOT_DIR"):
        page.screenshot(path=f"{folder}/{name}.png")
