from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.fake_realtime import serve, stop
from tests.test_time_travel_queries import BETWEEN, FIRST, NEW, OLD, SECOND, Region

DIST = Path(
    os.environ.get("PHEASANT_UI_DIST") or Path(__file__).resolve().parents[1] / "ui" / "dist"
)
SHOTS = os.environ.get("PHEASANT_SCREENSHOT_DIR")


def _shot(page, name):
    if SHOTS:
        page.wait_for_timeout(400)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _check(browser, url, sync_api, width, height):
    expect = sync_api.expect
    phone = width < 860
    page = browser.new_page(
        viewport={"width": width, "height": height}, is_mobile=phone, has_touch=phone
    )
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    try:
        page.goto(url)
        if phone:
            page.locator(".chat__float").get_by_role("button", name="Taxonomy").tap()
        page.locator('.source-card[data-source="docs"] .source-item__select').click()
        page.locator(".browser-row", has_text="pricing.md").first.click()
        viewer = page.locator(".viewer")
        expect(viewer).to_contain_text("ninety dollars")
        if phone:
            page.get_by_role("button", name="File details and actions").tap()
        picker = viewer.get_by_label("Version", exact=True)
        expect(picker).to_have_value("latest")
        picker.select_option(label="Mar 1, 2026 to May 1, 2026")
        expect(viewer).to_contain_text("forty dollars")
        expect(viewer).not_to_contain_text("ninety dollars")
        expect(viewer).to_contain_text("As it was on Mar 1, 2026. It has changed since.")
        _shot(page, f"version-{width}")
        viewer.get_by_role("button", name="show latest").click()
        expect(viewer).to_contain_text("ninety dollars")

        if phone:
            page.get_by_role("button", name="Back to chat").tap()
            page.get_by_role("button", name="Answer settings").tap()
        else:
            page.locator(".settings-anchor > .settings-chip").click()
        settings = page.get_by_role("dialog", name="Answer settings")
        settings.get_by_label("Answer as of a past date").fill(BETWEEN[:10])
        expect(settings).to_contain_text("as things stood on Apr 1, 2026")
        _shot(page, f"as-of-{width}")
        page.keyboard.press("Escape")
        with page.expect_request("**/assistant/chat/stream") as sent:
            page.locator(".composer textarea").fill("What does the enterprise plan cost?")
            page.locator(".composer textarea").press("Enter")
        assert sent.value.post_data_json["as_of"] == BETWEEN[:10]
        chip = page.locator('.trust-line__chip[data-chip="as_of"]')
        expect(chip).to_have_text("As of Apr 1, 2026", timeout=60000)
        _shot(page, f"answer-{width}")
        assert not errors, errors
    finally:
        page.close()


def test_the_ui_reads_a_past_version_and_asks_a_past_question(tmp_path, monkeypatch):
    try:
        from playwright import sync_api
    except ImportError:
        if os.environ.get("PHEASANT_REQUIRE_BROWSER"):
            raise
        pytest.skip("playwright is not installed")
    if not (DIST / "index.html").is_file():
        if os.environ.get("PHEASANT_REQUIRE_BROWSER"):
            pytest.fail("the web UI is not built")
        pytest.skip("the web UI is not built")
    region = Region(tmp_path, monkeypatch, history={"keep_days": None})
    region.write("pricing.md", OLD)
    region.sync(FIRST, "full")
    region.write("pricing.md", NEW)
    region.sync(SECOND)
    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    server, thread, url = serve(region.client().app)
    try:
        with sync_api.sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except sync_api.Error:
                if os.environ.get("PHEASANT_REQUIRE_BROWSER"):
                    raise
                pytest.skip("Chromium is not installed")
            try:
                _check(browser, url, sync_api, 1440, 960)
                _check(browser, url, sync_api, 390, 844)
            finally:
                browser.close()
    finally:
        stop(server, thread)
