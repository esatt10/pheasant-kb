from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("pheasant_capture")

from tests.test_ai_history import exchange  # noqa: E402
from tests.test_capture_browser import (  # noqa: E402
    Region,
    _playwright,
    _require_capture_ui,
    _signed_in,
)

pytestmark = pytest.mark.module_database

SIZES = {
    "desktop": {"viewport": {"width": 1440, "height": 900}},
    "phone": {"viewport": {"width": 390, "height": 844}, "has_touch": True, "is_mobile": True},
}
PLANTED = '<img src=x onerror="window.planted=1">'


@pytest.fixture(scope="module")
def shown(tmp_path_factory: pytest.TempPathFactory, _module_database: str):
    sync_api = _playwright()
    _require_capture_ui()
    patch = pytest.MonkeyPatch()
    region = Region(tmp_path_factory.mktemp("history"), patch, row_security=True)
    try:
        status, answer = region.call(
            "PUT", "ai-history/settings", {"products": {"claude-code": True, "codex": True}}
        )
        assert status == 200, answer
        yesterday = time.time() - 86_400
        events = [
            *exchange(
                "s-one",
                1,
                f"Why does kestrel restart twice? {PLANTED}",
                "A probe fails.",
                yesterday,
            ),
            *exchange(
                "s-two",
                1,
                "Move the shift rota to Tuesdays",
                "Done, the rota starts on Tuesday.",
                time.time() - 1800,
                product="codex",
                repo={"name": "rota", "root": "c:/work/rota"},
            ),
        ]
        status, answer = region.call("POST", "trail/agent-events", {"events": events})
        assert status == 200, answer
        with sync_api.sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                yield region, browser
            finally:
                browser.close()
    finally:
        region.close()
        patch.undo()


def _open(shown: Any, size: str, path: str) -> Any:
    region, browser = shown
    context = browser.new_context(**SIZES[size])
    _signed_in(context, region)
    page = context.new_page()
    page.set_default_timeout(30_000)
    page.goto(f"{region.url}{path}")
    return page


def _picture(page: Any, name: str) -> None:
    if folder := os.environ.get("PHEASANT_TEST_PICTURES"):
        page.screenshot(path=str(Path(folder) / f"{name}.png"), full_page=True)


@pytest.mark.parametrize("size", SIZES)
def test_every_view_opens_at_its_own_address_without_sideways_scroll(shown: Any, size: str) -> None:
    page = _open(shown, size, "/ai-history")
    page.get_by_text("Why does kestrel restart twice?").first.wait_for()
    assert page.evaluate("window.planted") is None
    assert page.locator(".aih-line", has_text="You said").first.is_visible()
    region = shown[0]
    for path, words in {
        "": "Move the shift rota to Tuesdays",
        "/channels": "harbour",
        "/topics": "No topics yet",
        "/products": "2 products are live.",
        "/patterns": "Exchanges by product",
    }.items():
        page.goto(f"{region.url}/ai-history{path}")
        page.get_by_text(words).first.wait_for()
        wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert wide <= 0, (path, wide)
        _picture(page, f"{size}{path.replace('/', '-') or '-timeline'}")
    assert page.get_by_text("AI history", exact=True).first.is_visible()


def test_a_rename_shows_in_the_timeline_and_is_undone_there(shown: Any) -> None:
    page = _open(shown, "desktop", "/ai-history/channels")
    page.get_by_role("link", name="harbour", exact=True).click()
    page.get_by_role("button", name="Rename", exact=True).first.click()
    page.get_by_label("New name").fill("Kestrel restart")
    page.keyboard.press("Enter")
    page.get_by_role("heading", name="Kestrel restart").wait_for()
    page.get_by_text("Also known as harbour").wait_for()
    _picture(page, "channel")
    page.reload()
    page.get_by_role("heading", name="Kestrel restart").wait_for()
    page.get_by_role("link", name="Timeline", exact=True).click()
    page.get_by_text("You renamed a channel").wait_for()
    page.get_by_role("button", name="Undo").first.click()
    page.get_by_text("Undone").first.wait_for()


def test_a_line_is_confirmed_and_the_view_survives_a_reload(shown: Any) -> None:
    page = _open(shown, "desktop", "/ai-history?product=claude-code")
    page.locator(".aih-event a").first.click()
    page.get_by_text("A probe fails.").wait_for()
    assert page.get_by_text("Assistant said").first.is_visible()
    page.get_by_role("button", name="Confirm", exact=True).click()
    page.get_by_text("You confirmed this").wait_for()
    _picture(page, "conversation")
    page.reload()
    page.get_by_text("You confirmed this").wait_for()


def test_pause_is_one_tap_and_forget_two_on_a_phone(shown: Any) -> None:
    page = _open(shown, "phone", "/ai-history/products")
    page.get_by_role("button", name="Pause everything").click()
    page.get_by_text("Everything is paused.").wait_for()
    page.get_by_role("button", name="Resume").click()
    page.get_by_text("2 products are live.").wait_for()
    page.get_by_role("button", name="Forget…").click()
    page.get_by_label("Forget what?").select_option("codex")
    page.get_by_role("button", name="Count what would go").click()
    page.get_by_text("This removes 1 conversation and 2 lines.").wait_for()
    page.get_by_role("button", name="Forget them").click()
    page.get_by_label("Forget what?").wait_for(state="detached")
    page.goto(f"{shown[0].url}/ai-history")
    page.get_by_text("Why does kestrel restart twice?").first.wait_for()
    assert page.get_by_text("Move the shift rota to Tuesdays").count() == 0
