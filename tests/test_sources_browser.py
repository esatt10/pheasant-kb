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


def _check_menu(browser, url, sync_api):
    for width, height in [(320, 568), (390, 720)]:
        page = browser.new_page(
            viewport={"width": width, "height": height}, is_mobile=True, has_touch=True
        )
        page.route(f"{url}/sources", _stub_sources)
        page.goto(f"{url}/sources")
        first = page.get_by_role("button", name="More for source-0")
        first.evaluate(
            "(button) => { const pageTop = button.closest('main').getBoundingClientRect().top; "
            "button.closest('.page').scrollTop += "
            "button.getBoundingClientRect().bottom - pageTop - 65; }"
        )
        first.tap()
        menu = page.get_by_role("menu", name="More for source-0")
        sync_api.expect(menu).to_be_visible()
        anchor = first.bounding_box()
        assert menu.bounding_box()["y"] >= anchor["y"] + anchor["height"]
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
        bounds = menu.bounding_box()
        assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width, bounds
        assert bounds["y"] + bounds["height"] < trigger.bounding_box()["y"], bounds
        assert bounds["y"] + bounds["height"] < nav_top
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
