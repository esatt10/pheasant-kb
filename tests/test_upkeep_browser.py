from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pheasant.deployment import memory_plan
from pheasant.services import upkeep
from pheasant.upkeep import pressure
from tests.fake_realtime import serve, stop
from tests.test_receipt_browser import DIST, browser  # noqa: F401
from tests.test_upkeep_surfaces import GB, Region

SHOTS = os.environ.get("PHEASANT_UPKEEP_SHOTS")
SIZES = [(390, 844), (1440, 900)]


@pytest.fixture()
def running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    region = Region(tmp_path)
    region.document()
    for letter in "bcd":
        region.image(letter, size=300_000)
    region.seen(1.1)
    region.keeper.look()
    done = threading.Event()

    def answer() -> None:
        while not done.wait(0.1):
            region.keeper.requests()

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    server, serving, url = serve(region.app)
    try:
        yield {"url": url, "region": region}
    finally:
        done.set()
        thread.join()
        stop(server, serving)


def _page(chromium: Any, url: str, size: tuple[int, int]) -> Any:
    page = chromium.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(f"{url}/admin?tab=health")
    page.get_by_role("region", name="Health", exact=True).wait_for()
    return page


def _fits(page: Any, name: str, size: tuple[int, int]) -> None:
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"{name} scrolls sideways by {wide}px at {size[0]}"
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}-{size[0]}.png", full_page=True)


@pytest.mark.parametrize("size", SIZES)
def test_preview_tidy_and_restore(
    browser: Any,  # noqa: F811
    running: dict[str, Any],
    size: tuple[int, int],
) -> None:
    page = _page(browser, running["url"], size)
    assert page.get_by_text("Everything is working.").count() == 1
    assert page.get_by_role("button", name="Health: Healthy").count() == 1
    _fits(page, "health", size)
    page.get_by_role("button", name="Preview a tidy").click()
    page.get_by_text("Nothing has changed yet").wait_for()
    _fits(page, "preview", size)
    page.get_by_role("button", name="Hold 879 KB for 14 days").click()
    page.get_by_text("Every step is in the record.").wait_for()
    page.get_by_role("button", name="Back to Health").click()
    page.get_by_role("button", name="Open held items (3)").click()
    restore = page.get_by_role("button", name="Restore Image").first
    restore.wait_for()
    _fits(page, "held", size)
    restore.click()
    page.get_by_text("Restored today").wait_for()
    assert page.get_by_role("button", name="Restore Image").count() == 2
    page.close()


@pytest.mark.parametrize("size", SIZES)
def test_what_needs_a_person_says_what_still_works(
    browser: Any,  # noqa: F811
    running: dict[str, Any],
    size: tuple[int, int],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal: 10171187 kB\nMemAvailable: 5000000 kB\n")
    monkeypatch.setattr(pressure, "MEMINFO", meminfo)
    monkeypatch.setenv(memory_plan.LIMITS_ENV, "api=9g,indexer=9g")
    monkeypatch.setattr(pressure, "_usage", lambda path: (1, 1000 * GB, 4 * GB))
    pressure._disks = None
    upkeep.forget()
    page = _page(browser, running["url"], size)
    page.get_by_role("button", name="Health: Needs you").wait_for()
    assert page.locator(".health-badge__label").is_visible()
    assert page.get_by_text("You can still ask and delete. New content waits, because").count() == 1
    page.get_by_role("button", name="See the new settings").click()
    assert page.get_by_text("PHEASANT_INDEXER_MEMORY=").count() == 1
    _fits(page, "needs", size)
    page.goto(f"{running['url']}/activity")
    page.get_by_role("button", name="Needs attention 2").wait_for()
    _fits(page, "activity", size)
    page.close()
