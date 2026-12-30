from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.fake_realtime import serve, stop
from tests.test_receipt_browser import DIST, browser  # noqa: F401
from tests.test_upkeep_surfaces import Region

SHOTS = os.environ.get("PHEASANT_ADMIN_SHOTS")
SIZES = [(360, 740), (1440, 900)]
OLD = {
    "web-search": "Web search",
    "telemetry": "Telemetry",
    "controls": "Kill switch",
    "answers": "Kept answers and live sources",
    "agents": "Agents over A2A",
}


@pytest.fixture()
def url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    server, serving, address = serve(Region(tmp_path).app)
    try:
        yield address
    finally:
        stop(server, serving)


def _fits(page: Any, name: str, size: tuple[int, int]) -> None:
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/admin-{name}-{size[0]}.png", full_page=True)
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"{name} scrolls sideways by {wide}px at {size[0]}"
    small = page.evaluate(
        "[...document.querySelectorAll('.admin-page .settings-list *')].filter(e => "
        "e.childElementCount === 0 && e.textContent.trim() && "
        "parseFloat(getComputedStyle(e).fontSize) < 12).map(e => e.textContent)"
    )
    assert not small, f"{name} has text under 12px: {small}"


@pytest.mark.parametrize("size", SIZES)
def test_adm_1_and_adm_2_a_setting_is_found_changed_reset_and_locked(
    browser: Any,  # noqa: F811
    url: str,
    size: tuple[int, int],
) -> None:
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    broken: list[str] = []
    page.on("pageerror", lambda error: broken.append(str(error)))
    page.goto(f"{url}/admin")
    areas = page.get_by_role("tablist", name="Administration areas").get_by_role("tab")
    areas.first.wait_for()
    assert 6 <= areas.count() <= 7
    page.get_by_label("Find a setting").fill("trash")
    row = page.locator('[data-setting="agents.hold_days"]')
    row.wait_for()
    assert row.get_by_text("In Agents, Approvals and deletes").count() == 1
    _fits(page, "found", size)
    page.goto(f"{url}/admin?tab=approvals")
    row.get_by_label(re.compile("Deleted things are kept")).fill("30")
    row.get_by_role("button", name="Save").press("Enter")
    row.get_by_text("Changed. Standard is 14 days").wait_for()
    _fits(page, "approvals", size)
    row.get_by_role("button", name="Reset Deleted things are kept").click()
    row.get_by_text("Standard", exact=True).wait_for()
    page.goto(f"{url}/admin?tab=sessions")
    row = page.locator('[data-setting="agent_session.web"]')
    row.get_by_label(re.compile("^Lock")).click()
    row.get_by_text("Locked by an Admin").wait_for()
    _fits(page, "sessions", size)
    for tab in ("schedules", "web", "answers", "saved", "guard", "limits", "controls"):
        page.goto(f"{url}/admin?tab={tab}")
        page.locator(".settings-list__row, .controls-card").first.wait_for()
        page.wait_for_timeout(300)
        _fits(page, tab, size)
    assert not broken, broken


def test_adm_2_every_old_tab_address_still_opens_its_page(browser: Any, url: str) -> None:  # noqa: F811
    page = browser.new_page()
    for tab, label in OLD.items():
        page.goto(f"{url}/admin?tab={tab}")
        chosen = page.locator('.admin-tabs--pages [role="tab"][aria-selected="true"]')
        chosen.wait_for()
        assert chosen.inner_text() == label


@pytest.mark.parametrize("size", SIZES)
def test_a_long_page_is_crossed_without_scrolling_through_it(
    browser: Any,  # noqa: F811
    url: str,
    size: tuple[int, int],
) -> None:
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    broken: list[str] = []
    page.on("pageerror", lambda error: broken.append(str(error)))
    page.goto(f"{url}/admin?tab=config")
    opener = page.get_by_role("button", name="On this page")
    opener.wait_for()
    top = "document.querySelector('#main .page').scrollTop"
    opener.press("Enter")
    panel = page.get_by_role("navigation", name="On this page")
    sections = panel.get_by_role("listitem")
    assert sections.count() > 1
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/jump-{size[0]}.png")
    box = panel.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= size[0] and box["y"] >= 0
    name = sections.last.inner_text()
    sections.last.get_by_role("button").click()
    page.wait_for_function(f"{top} > 100")
    assert panel.count() == 0
    page.wait_for_function("name => document.activeElement.textContent.includes(name)", arg=name)
    page.get_by_role("button", name="Back to top").click()
    page.wait_for_function(f"{top} < 5")
    opener.press("Enter")
    page.keyboard.press("Escape")
    assert panel.count() == 0
    page.goto(f"{url}/watches")
    page.get_by_role("heading", level=1).wait_for()
    page.wait_for_timeout(600)
    assert opener.count() == 0, "a short page has nothing to jump across"
    assert not broken


@pytest.mark.parametrize("size", SIZES)
def test_a_long_chat_lists_its_questions_clear_of_the_composer(
    browser: Any,  # noqa: F811
    url: str,
    size: tuple[int, int],
) -> None:
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    away = [r"**/assistant/chat*", r"**/assistant/chat/**", "**/agent/talk"]
    for address in away:
        page.route(address, lambda route: route.fulfill(status=502, body="<html>away</html>"))
    late: list[Any] = []
    page.route("**/overview*", late.append)
    page.goto(url)
    box = page.get_by_label("Ask a question")
    asked = [
        f"{name} question " + "with many words " * 250 for name in ("First", "Second", "Third")
    ]
    for number, words in enumerate(asked, start=1):
        box.fill(words)
        box.press("Enter")
        page.locator(".banner--error").nth(number - 1).wait_for()
        if number == 1:
            page.unroute("**/overview*")
            with page.expect_response("**/overview*") as told:
                for held in late:
                    held.continue_()
            assert told.value.json()["has_content"] is False
            page.wait_for_timeout(1500)
            assert page.get_by_text("Nothing indexed yet").count() == 0
    said = page.locator(".banner--error").last.inner_text()
    assert "not answering right now" in said and "502" not in said
    assert page.get_by_role("button", name="Try again").count() == 1
    opener = page.get_by_role("button", name="On this page")
    opener.wait_for()
    button = opener.bounding_box()
    chat = page.locator(".chat__scroll").bounding_box()
    assert button["y"] + button["height"] <= chat["y"] + chat["height"]
    opener.click()
    sections = page.get_by_role("navigation", name="On this page").get_by_role("listitem")
    assert [text.split()[0] for text in sections.all_inner_texts()] == ["First", "Second", "Third"]
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/jump-chat-{size[0]}.png")
    sections.first.get_by_role("button").click()
    page.wait_for_function("document.querySelector('.chat__scroll').scrollTop < 60")
