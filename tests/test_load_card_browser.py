from __future__ import annotations

from typing import Any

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
            shown = card.inner_text().lower()
            assert "41%" in shown and not any(word in shown for word in JARGON)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.evaluate("!document.activeElement?.closest('.load-card')")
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
