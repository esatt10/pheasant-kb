from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pheasant.persistence import wiki_tables as tables
from pheasant.security import workers
from pheasant.services import draft_checks, wiki_identity, wiki_upkeep
from tests.fake_realtime import serve, stop
from tests.test_living_wiki import FACTS, Writer
from tests.test_receipt_browser import DIST, browser  # noqa: F401
from tests.test_upkeep_surfaces import Region

SHOTS = os.environ.get("PHEASANT_WIKI_SHOTS")
SIZES = [(360, 740), (1440, 900)]


@pytest.fixture()
def url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    monkeypatch.setattr(draft_checks, "writer_model", lambda *_a, **_k: Writer())
    region = Region(tmp_path)
    context = region.app.state.services
    region.config.wiki.enabled = True
    source = next(one for one in region.config.sources if one.path)
    for name, fact in FACTS.items():
        (Path(source.path) / name).write_text(f"# {name}\n\n{fact}\n", encoding="utf-8")
    region.app.state.engine.sync_source(source.name, "incremental")
    with workers.act_as(wiki_identity.WRITER):
        kb_id = context.knowledge_base()
        tables.note_changes(context.state, kb_id, wiki_upkeep.source_of(context), {source.name})
        worker = wiki_upkeep.Worker(context)
        worker._looked = 1e12
        assert worker.tick() >= 1
    server, serving, address = serve(region.app)
    try:
        yield address
    finally:
        stop(server, serving)


def _fits(page: Any, name: str, width: int) -> None:
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/wiki-{name}-{width}.png", full_page=True)
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"{name} scrolls sideways by {wide}px at {width}"
    small = page.evaluate(
        "[...document.querySelectorAll('.wiki *')].filter(e => e.childElementCount === 0 && "
        "e.textContent.trim() && parseFloat(getComputedStyle(e).fontSize) < 12)"
        ".map(e => e.textContent)"
    )
    assert not small, f"{name} has text under 12px: {small}"


@pytest.mark.parametrize("size", SIZES)
def test_ui_1_a_page_is_found_read_edited_undone_watched_and_deleted(
    browser: Any,  # noqa: F811
    url: str,
    size: tuple[int, int],
) -> None:
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    broken: list[str] = []
    page.on("pageerror", lambda error: broken.append(str(error)))
    page.goto(f"{url}/wiki")
    page.get_by_role("heading", name="Wiki", exact=True).wait_for()
    entry = page.get_by_role("button", name="Harbor Ledger")
    entry.wait_for()
    _fits(page, "list", size[0])
    page.get_by_label("Find a page").fill("nothing like it")
    page.get_by_text("No page has those words.").wait_for()
    page.get_by_label("Find a page").fill("harbor")
    entry.press("Enter")
    article = page.get_by_role("article", name="Harbor Ledger")
    article.get_by_text("Harbor Ledger keeps ten years of invoices.").wait_for()
    assert article.locator(".wiki__mark").count() == 0
    assert article.get_by_role("button", name="Source 1").count() == 1
    _fits(page, "page", size[0])
    article.get_by_role("button", name="Edit", exact=True).click()
    article.get_by_role("button", name="Edit: Harbor Ledger keeps ten years").click()
    article.get_by_role("textbox", name="Sentence").fill("Harbor Ledger can fly.")
    _fits(page, "edit", size[0])
    article.get_by_role("button", name="Save").click()
    article.get_by_text("not backed").wait_for()
    article.get_by_role("button", name="Undo last change").click()
    article.get_by_text("Harbor Ledger keeps ten years of invoices.").wait_for()
    article.get_by_role("button", name="Watch", exact=True).click()
    article.get_by_role("button", name="Stop watching").wait_for()
    article.locator("summary", has_text="What changed").click()
    article.get_by_text("The last change was taken back.").wait_for()
    _fits(page, "log", size[0])
    article.get_by_role("button", name="Delete page").click()
    card = article.get_by_role("group", name="Delete this page")
    card.get_by_role("button", name="Keep it").click()
    article.get_by_role("button", name="Source 1").click()
    page.wait_for_url(f"{url}/")
    assert not broken, broken
