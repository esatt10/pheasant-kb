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


def _settled(page, locator):
    page.locator(".quick-add-inline").wait_for(state="attached")
    boxes: list = []
    for _ in range(40):
        boxes = [*boxes[-2:], locator.bounding_box()]
        if len(boxes) == 3 and boxes[0] is not None and boxes.count(boxes[0]) == 3:
            return
        page.wait_for_timeout(250)


def _check_menu(browser, url, sync_api):
    for width, height in [(320, 568), (390, 720)]:
        page = browser.new_page(
            viewport={"width": width, "height": height}, is_mobile=True, has_touch=True
        )
        page.route("**/sources", _stub_sources)
        page.goto(f"{url}/sources")
        first = page.get_by_role("button", name="More for source-0")
        _settled(page, first)
        first.tap()
        menu = page.get_by_role("menu", name="More for source-0")
        sync_api.expect(menu).to_be_visible()
        _wait_for_fit(page, first)
        first.evaluate("(button) => { button.closest('tr').style.marginTop = '18px'; }")
        _wait_for_fit(page, first)
        page.touchscreen.tap(5, 5)
        sync_api.expect(menu).to_have_count(0)

        trigger = page.get_by_role("button", name="More for source-4")
        trigger.scroll_into_view_if_needed()
        nav = page.get_by_role("navigation", name="Main", exact=True)
        nav_top = nav.bounding_box()["y"]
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


def _check_mobile_taxonomy_switch(browser, url, sync_api):
    page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    try:
        page.goto(url)
        chat = page.get_by_role("tab", name="Chat")
        sources = page.get_by_role("tab", name="Sources")
        sources.tap()
        page.get_by_title("Browse architecture-notes's folders and files beside the chat").tap()
        taxonomy = page.get_by_role("region", name="Source browser")
        sync_api.expect(taxonomy.get_by_role("navigation", name="Folder")).to_contain_text(
            "architecture-notes"
        )
        chat.tap()
        sync_api.expect(taxonomy).to_have_count(0)
        sources.tap()
        sync_api.expect(taxonomy).to_have_count(0)
        page.get_by_role("tab", name="Taxonomy").tap()
        sync_api.expect(taxonomy.get_by_role("navigation", name="Folder")).to_contain_text(
            "architecture-notes"
        )
    finally:
        page.close()


def _check_empty_source_removal(browser, url, sync_api):
    page = browser.new_page(viewport={"width": 1440, "height": 960})
    try:
        page.goto(f"{url}/sources")
        page.get_by_role("button", name="More for failed-import").click()
        page.get_by_role("menuitem", name="Browse files").click()
        taxonomy = page.get_by_role("region", name="Source browser")
        sync_api.expect(taxonomy.get_by_text("This folder holds nothing indexed.")).to_be_visible()
        rail = page.locator('[data-tile="sources"]')
        composer = page.locator(".composer textarea")
        sync_api.expect(rail).to_have_count(0)
        sync_api.expect(composer).to_be_visible()

        page.get_by_role("button", name="Show sources", exact=True).click()
        sync_api.expect(rail).to_be_visible()
        sync_api.expect(taxonomy).to_have_count(0)
        page.get_by_role("button", name="Taxonomy", exact=True).click()
        sync_api.expect(rail).to_have_count(0)
        sync_api.expect(taxonomy.get_by_text("This folder holds nothing indexed.")).to_be_visible()
        taxonomy.get_by_role("button", name="Remove source", exact=True).click()
        with page.expect_response(
            lambda response: (
                response.url.endswith("/sources/failed-import")
                and response.request.method == "DELETE"
            )
        ) as removal:
            taxonomy.get_by_role("button", name="Confirm remove source").click()
        assert removal.value.ok, removal.value.text()
        sync_api.expect(taxonomy.get_by_role("button", name="Remove source")).to_have_count(0)
        assert not any(
            source["name"] == "failed-import"
            for source in page.request.get(f"{url}/sources").json()
        )
    finally:
        page.close()


def test_source_actions_fit_above_the_phone_navigation(loaded_config, monkeypatch, tmp_path):
    from pheasant.api.app import create_app

    required = os.environ.get("PHEASANT_REQUIRE_BROWSER") == "1"
    if not (DIST / "index.html").is_file():
        (pytest.fail if required else pytest.skip)("Build the web UI before running browser tests")
    if required:
        from playwright import sync_api
    else:
        sync_api = pytest.importorskip("playwright.sync_api")

    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    from pheasant.config.schema import PheasantConfig
    from pheasant.registry.source_registry import SourceRegistry

    app = create_app(loaded_config)
    source = PheasantConfig.model_validate(
        {
            "sources": [
                {
                    "name": "failed-import",
                    "type": "markdown_folder",
                    "path": str(tmp_path / "missing"),
                    "sync": {"on_startup": False},
                }
            ]
        }
    ).sources[0]
    SourceRegistry(loaded_config, app.state.state).install(source.model_dump(mode="json"))
    result = app.state.engine.sync_source(source.name, "incremental")
    assert result.status == "path_missing" and result.indexed_artifacts == 0
    server, thread, url = serve(app)
    try:
        with sync_api.sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except sync_api.Error as exc:
                (pytest.fail if required else pytest.skip)(f"Chromium unavailable: {exc}")

            try:
                _check_menu(browser, url, sync_api)
                _check_mobile_taxonomy_switch(browser, url, sync_api)
                _check_empty_source_removal(browser, url, sync_api)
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
