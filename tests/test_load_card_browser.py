from __future__ import annotations

from typing import Any

import pytest

from tests.test_receipt_browser import browser, region  # noqa: F401

JARGON = ("claimed", "chunk", "lane", "partition")


def _listing(coverage: dict[str, Any], waiting: dict[str, Any] | None) -> Any:
    def answer(route: Any) -> None:
        if route.request.resource_type != "fetch":
            route.continue_()
            return
        real = route.fetch()
        body = real.json()
        for item in body.get("items") or []:
            if item.get("source") == "notes":
                item["coverage"], item["waiting_for"] = coverage, waiting
        route.fulfill(status=200, json=body)

    return answer


def test_one_card_says_what_can_be_asked(browser: Any, region: dict) -> None:  # noqa: F811
    done = {"state": "ready", "percent": 100}
    span = {"low": 40, "high": 90}
    meaning = {"state": "loading", "percent": 41, "remaining_seconds": span, "slow": False}
    coverage = {"words": done, "meaning": meaning, "links": done}
    context = browser.new_context(viewport={"width": 360, "height": 780})
    page = context.new_page()
    try:
        page.route("**/activity/stream*", lambda route: route.abort())
        page.route("**/activity", _listing(coverage, None))
        page.route("**/activity?*", _listing(coverage, None))
        page.goto(f"{region['url']}/sources")
        page.get_by_role("button", name="Sync", exact=True).first.click(timeout=15_000)
        for path in ("/sources", "/activity", "/"):
            page.goto(f"{region['url']}{path}")
            card = page.locator(".load-card").first
            card.wait_for(timeout=30_000)
            status = card.get_by_role("status").inner_text()
            assert "ask about all of it by words now" in status
            if path == "/":
                card.get_by_role("button", name="Details").click()
            shown = card.inner_text().lower()
            assert "41%" in shown and not any(word in shown for word in JARGON)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.evaluate("!document.activeElement?.closest('.load-card')")
    finally:
        context.close()


@pytest.mark.parametrize("size", [(390, 844), (1280, 800)])
def test_the_chat_keeps_its_room_and_the_notice_can_be_dismissed(
    browser: Any,  # noqa: F811
    region: dict,  # noqa: F811
    size: tuple[int, int],
) -> None:
    done = {"state": "ready", "percent": 100}
    coverage = {
        "words": done,
        "meaning": {"state": "loading", "percent": 41, "remaining_seconds": None, "slow": False},
        "links": {"state": "loading", "percent": None},
    }
    context = browser.new_context(viewport={"width": size[0], "height": size[1]})
    page = context.new_page()
    try:
        page.route("**/activity/stream*", lambda route: route.abort())
        page.route("**/activity", _listing(coverage, None))
        page.route("**/activity?*", _listing(coverage, None))
        page.goto(f"{region['url']}/sources")
        page.get_by_role("button", name="Sync", exact=True).first.click(timeout=15_000)
        page.goto(f"{region['url']}/")
        card = page.locator(".load-card")
        card.wait_for(timeout=30_000)
        assert card.bounding_box()["height"] <= 72
        card.get_by_role("button", name="Details").click()
        assert "41%" in card.inner_text()
        assert card.bounding_box()["height"] <= size[1] * 0.4
        card.get_by_role("button", name="Dismiss what is loading").click()
        card.wait_for(state="detached")
        with page.expect_response("**/activity?*", timeout=30_000):
            page.reload()
        page.locator(".composer").wait_for()
        page.wait_for_timeout(1_000)
        assert card.count() == 0

        page.goto(f"{region['url']}/sources")
        card.wait_for(timeout=30_000)
        card.get_by_role("button", name="Dismiss notes").click()
        card.wait_for(state="detached")

        coverage["meaning"] = done
        page.evaluate("sessionStorage.clear()")
        page.goto(f"{region['url']}/activity")
        card.wait_for(timeout=30_000)
        assert "Links to your other sources" in card.inner_text()
        with page.expect_response("**/activity?*", timeout=30_000):
            page.goto(f"{region['url']}/")
        page.locator(".composer").wait_for()
        page.wait_for_timeout(1_000)
        assert card.count() == 0
    finally:
        context.close()


def test_an_unreadable_address_is_caught_before_it_is_added(
    browser: Any,  # noqa: F811
    region: dict,  # noqa: F811
) -> None:
    context = browser.new_context(viewport={"width": 1100, "height": 800})
    page = context.new_page()
    try:
        page.goto(f"{region['url']}/sources")
        box = page.get_by_label("Paste one or more paths")
        box.fill("/no/such/folder/anywhere")
        page.locator(".address-check__row[data-readable='false']").wait_for(timeout=20_000)
        assert page.get_by_role("button", name="Add and index").is_disabled()
    finally:
        context.close()
