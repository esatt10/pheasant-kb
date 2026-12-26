from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.drafting import ScriptedModel
from tests.fake_realtime import free_port, serve, stop
from tests.test_drafts import Region, model, written  # noqa: F401

DIST = Path(
    os.environ.get("PHEASANT_UI_DIST") or Path(__file__).resolve().parents[1] / "ui" / "dist"
)
WAIT = 15000
DESKTOP = {"width": 1440, "height": 900}
PHONE = {"width": 390, "height": 800}


@pytest.fixture()
def sync_api() -> Any:
    required = os.environ.get("PHEASANT_REQUIRE_BROWSER") == "1"
    if not (DIST / "index.html").is_file():
        (pytest.fail if required else pytest.skip)("Build the web UI before running browser tests")
    if required:
        from playwright import sync_api
    else:
        sync_api = pytest.importorskip("playwright.sync_api")
    return sync_api


class Open:
    def __init__(self, sync_api: Any, browser: Any, region: Region, url: str, draft: dict) -> None:
        self.expect = sync_api.expect
        self.browser, self.region, self.url, self.draft = browser, region, url, draft

    def page(self, viewport: dict[str, int]) -> Any:
        page = self.browser.new_context(viewport=viewport).new_page()
        page.set_default_timeout(WAIT)
        return page

    def pane(self, page: Any) -> Any:
        return page.locator(f"[data-draft='{self.draft['id']}']")

    def from_artifacts(self, page: Any) -> None:
        page.goto(f"{self.url}/artifacts")
        page.get_by_text(self.draft["title"]).first.click()
        page.get_by_role("button", name="Open draft").click()
        self.expect(self.pane(page)).to_be_visible(timeout=WAIT)

    def start(self, page: Any, at: int, line: str) -> None:
        self.pane(page).locator(".draft-section").nth(at).get_by_role("button", name="Edit").click()
        box = page.locator(".draft-edit textarea")
        box.fill(f"{box.input_value()}\n\n{line}")

    def save(self, page: Any, name: str = "Save section") -> None:
        page.get_by_role("button", name=name).click()

    def saved(self, page: Any, line: str) -> None:
        self.expect(page.locator(".draft-edit")).to_have_count(0, timeout=WAIT)
        self.expect(page.locator(".draft__text").get_by_text(line)).to_be_visible(timeout=WAIT)
        assert line in self.text()

    def text(self) -> str:
        found = self.region.get(f"/drafts/{self.draft['id']}")
        return "\n".join(section["markdown"] for section in found["sections"])

    def elsewhere(self, **change: Any) -> None:
        sent = self.region.client.patch(f"/drafts/{self.draft['id']}", json=change)
        assert sent.status_code == 200, sent.text


@pytest.fixture()
def opened(
    sync_api: Any,
    monkeypatch: pytest.MonkeyPatch,
    loaded_config: Any,
    model: ScriptedModel,  # noqa: F811
) -> Iterator[Open]:
    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    region = Region(loaded_config)
    draft = written(region, model)
    server, thread, url = serve(region.app, free_port())
    try:
        with sync_api.sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except sync_api.Error as exc:
                required = os.environ.get("PHEASANT_REQUIRE_BROWSER") == "1"
                (pytest.fail if required else pytest.skip)(f"Chromium unavailable: {exc}")
            try:
                yield Open(sync_api, browser, region, url, draft)
            finally:
                browser.close()
    finally:
        stop(server, thread)
        region.app.state.engine.close()


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone"])
def test_a_draft_is_editable_after_a_refresh_and_when_reopened(
    opened: Open, viewport: dict[str, int]
) -> None:
    page = opened.page(viewport)
    opened.from_artifacts(page)
    page.reload()
    opened.expect(opened.pane(page)).to_be_visible(timeout=WAIT)
    opened.start(page, 0, "Written after the refresh.")
    opened.save(page)
    opened.saved(page, "Written after the refresh.")
    if viewport is PHONE:
        page.get_by_role("button", name="← Chat").click()
        opened.expect(opened.pane(page)).to_have_count(0)
        page.reload()
        opened.expect(page.get_by_role("textbox", name="Ask a question")).to_be_visible()
        opened.expect(opened.pane(page)).to_have_count(0)
    opened.from_artifacts(page)
    opened.start(page, 0, "Written after reopening.")
    opened.save(page)
    opened.saved(page, "Written after reopening.")


def test_a_page_behind_the_draft_still_saves_what_nobody_else_touched(opened: Open) -> None:
    page = opened.page(DESKTOP)
    opened.from_artifacts(page)
    opened.start(page, 0, "Typed on the older page.")
    opened.elsewhere(title="Renamed elsewhere")
    opened.save(page)
    opened.saved(page, "Typed on the older page.")
    assert opened.region.get(f"/drafts/{opened.draft['id']}")["title"] == "Renamed elsewhere"

    page.locator("[data-sentence]").last.click()
    opened.elsewhere(title="Renamed again")
    before = page.locator("[data-sentence]").count()
    page.get_by_role("group", name="Fix this sentence").get_by_role("button", name="Remove").click()
    opened.expect(page.locator("[data-sentence]")).to_have_count(before - 1, timeout=WAIT)


def test_a_section_changed_elsewhere_is_never_overwritten_unasked(opened: Open) -> None:
    page = opened.page(DESKTOP)
    opened.from_artifacts(page)
    opened.start(page, 0, "Mine.")
    section = opened.draft["sections"][0]["id"]
    opened.elsewhere(section=section, markdown="Theirs.")
    opened.save(page)
    opened.expect(page.get_by_role("alert")).to_contain_text("changed somewhere else")
    assert "Theirs." in opened.text() and "Mine." not in opened.text()
    assert "Mine." in page.locator(".draft-edit textarea").input_value()
    opened.save(page, "Replace section")
    opened.saved(page, "Mine.")
