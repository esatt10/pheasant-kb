"""Keep the Sources action menu usable on a scrolled phone screen."""

import os
from pathlib import Path

import pytest

from tests.fake_realtime import serve, stop

DIST = Path(__file__).resolve().parents[1] / "ui" / "dist"


def _stub_sources(route):
    if route.request.resource_type == "document":
        route.continue_()
    else:
        route.fulfill(
            json=[
                {"name": f"source-{i}", "type": "web_collection", "enabled": True} for i in range(8)
            ]
        )


def _wait_for_fit(page, trigger, *, above=False):
    page.wait_for_function(
        """({button, above}) => {
            const popup = document.getElementById(button.getAttribute('aria-controls'));
            if (!popup) return false;
            const menu = popup.getBoundingClientRect();
            const anchor = button.getBoundingClientRect();
            const nav = document.querySelector('nav.appnav').getBoundingClientRect();
            const gap = above ? anchor.top - menu.bottom
                : Math.max(anchor.top - menu.bottom, menu.top - anchor.bottom);
            return gap >= 5 && gap <= 7 && menu.left >= 0 && menu.right <= innerWidth
                && menu.bottom <= nav.top;
        }""",
        arg={"button": trigger.element_handle(), "above": above},
        timeout=5000,
    )


def _check_menu(browser, url, sync_api):
    for width, height in [(320, 568), (390, 720)]:
        page = browser.new_page(
            viewport={"width": width, "height": height}, is_mobile=True, has_touch=True
        )
        page.route("**/sources", _stub_sources)
        page.goto(f"{url}/sources")
        first = page.get_by_role("button", name="More for source-0")
        first.tap()
        menu = page.get_by_role("menu", name="More for source-0")
        sync_api.expect(menu).to_be_visible()
        _wait_for_fit(page, first)
        # A late status row or a font swap can move the anchor without scrolling.
        first.evaluate("(button) => { button.closest('tr').style.marginTop = '18px'; }")
        _wait_for_fit(page, first)
        page.touchscreen.tap(5, 5)
        sync_api.expect(menu).to_have_count(0)

        trigger = page.get_by_role("button", name="More for source-4")
        trigger.scroll_into_view_if_needed()
        nav = page.get_by_role("navigation", name="Main", exact=True)
        nav_top = nav.bounding_box()["y"]
        # Recreate tapping the card near the bottom of the scrollable Sources view.
        trigger.evaluate(
            "(button, y) => { button.closest('.page').scrollTop += "
            "button.getBoundingClientRect().bottom - y; }",
            nav_top - 12,
        )
        trigger.tap()
        menu = page.get_by_role("menu", name="More for source-4")
        sync_api.expect(menu).to_be_visible()
        _wait_for_fit(page, trigger, above=True)
        page.keyboard.press("End")
        sync_api.expect(menu.get_by_role("menuitem", name="Remove…")).to_be_focused()
        page.keyboard.press("Escape")
        sync_api.expect(menu).to_have_count(0)
        sync_api.expect(trigger).to_be_focused()
        page.close()


def test_source_actions_fit_above_the_phone_navigation(loaded_config, monkeypatch):
    from pheasant.api.app import create_app

    required = os.environ.get("PHEASANT_REQUIRE_BROWSER") == "1"
    if not (DIST / "index.html").is_file():
        (pytest.fail if required else pytest.skip)("Build the web UI before running browser tests")
    if required:
        from playwright import sync_api
    else:
        sync_api = pytest.importorskip("playwright.sync_api")

    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    server, thread, url = serve(create_app(loaded_config))
    try:
        with sync_api.sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except sync_api.Error as exc:
                (pytest.fail if required else pytest.skip)(f"Chromium unavailable: {exc}")

            try:
                _check_menu(browser, url, sync_api)
            finally:
                browser.close()
            if Path(playwright.webkit.executable_path).is_file():
                webkit = playwright.webkit.launch()
                try:
                    _check_menu(webkit, url, sync_api)
                finally:
                    webkit.close()
    finally:
        stop(server, thread)
