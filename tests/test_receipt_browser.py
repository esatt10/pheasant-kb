"""A write's receipt in a real browser: "Searchable now" never before the watermark.

The real region serving the built web UI and Chromium. A person presses Sync
on the Sources page; the receipt in the corner says **Received** at once, and
**Searchable now** only once the source's watermark has passed the write's
token. To prove the second half rather than hope for it, the browser's
``GET /visibility/wait`` answers are intercepted: the first two are replaced
by answers that *claim* ``visible: true`` while naming a watermark one short
of the token, which is the shape a confused or stale server would send. The
receipt must stay at Received through both, and turn only after an answer
that proves it, which the test checks against the server's own watermark row
and against the time each answer reached the page.

Needs the built UI (``ui/dist``) and Chromium; skipped without either unless
``PHEASANT_REQUIRE_BROWSER=1`` (the CI browser job), like
``tests/test_dictation_browser.py``.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.fake_realtime import serve, stop

REQUIRED = os.environ.get("PHEASANT_REQUIRE_BROWSER") == "1"
DIST = Path(__file__).resolve().parents[1] / "ui" / "dist"
LIES = 2

#: Each stage the receipt shows, with the time it first showed (ms, epoch).
WATCH_STAGES = """
window.__stages = [];
new MutationObserver(() => {
  for (const el of document.querySelectorAll('.receipt[data-stage]')) {
    const stage = el.dataset.stage;
    const seen = window.__stages.map((s) => s.stage);
    if (!seen.includes(stage)) {
      window.__stages.push({ stage, at: Date.now(), token: el.dataset.token });
    }
  }
}).observe(document, {
  subtree: true, childList: true, attributes: true, attributeFilter: ['data-stage'],
});
"""


def _skip(reason: str) -> None:
    if REQUIRED:
        pytest.fail(f"{reason} (PHEASANT_REQUIRE_BROWSER=1)")
    pytest.skip(reason)


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        _skip("playwright is not installed")
    if not (DIST / "index.html").is_file():
        _skip("the web UI is not built (cd ui && npm ci && npm run build)")
    from tests.test_dictation_browser import _launch

    with sync_playwright() as playwright:
        chromium = _launch(playwright)
        try:
            yield chromium
        finally:
            chromium.close()


@pytest.fixture
def region(tmp_path, monkeypatch) -> Iterator[dict[str, Any]]:
    from pheasant.api.app import create_app
    from pheasant.config.schema import PheasantConfig
    from pheasant.mcp_server.tools import PheasantTools

    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "lanes.md").write_text("# Lanes\n\nOne lane per source.\n", encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "receipts",
                "defaults": "standalone",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path),
                "exports_path": str(tmp_path / "exports"),
            },
            "server": {"host": "127.0.0.1"},
            "storage": {"graph_snapshots": False},
            "sources": [
                {"name": "notes", "type": "markdown_folder", "path": str(notes)},
            ],
            "assistant": {"provider": "none"},
        }
    )
    tools = PheasantTools(config)
    tools.engine.sync_source("notes", "full")
    app = create_app(config, config_path=str(tmp_path / "pheasant.yaml"))
    server, thread, url = serve(app)
    try:
        yield {"url": url, "state": tools.engine.state, "kb": config.knowledge_base_id}
    finally:
        stop(server, thread)


def test_sync_link_survives_resize_reload_and_back(browser: Any, region: dict) -> None:
    """A missing claim must not let another press enqueue the same work."""
    context = browser.new_context()
    page = context.new_page()
    starts = []

    def enqueue(route: Any) -> None:
        starts.append(route.request.url)
        route.fulfill(json={"status": "queued", "source_id": "notes", "request_id": "req-42"})

    try:
        page.route("**/sync/notes", enqueue)
        page.goto(f"{region['url']}/sources")
        sync = page.get_by_role("button", name="Sync", exact=True).first
        sync.wait_for(timeout=15_000)
        for width in (320, 390, 599, 600, 1239, 1240):
            page.set_viewport_size({"width": width, "height": 850})
            assert page.locator(".appnav__primary a .appnav__label").evaluate_all(
                "labels => labels.map(label => label.textContent.trim())"
            ) == ["Ask", "Sources", "Graph", "Knowledge Builder", "Artifacts", "Activity"]
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_role("searchbox", name="Filter sources by name").fill("notes")
        sync.click()
        link = page.get_by_role("link", name="View sync activity").first
        link.wait_for()
        page.reload()
        link.wait_for()
        page.set_viewport_size({"width": 390, "height": 850})
        assert page.locator("button[data-sync-origin='notes']").first.is_disabled()
        link.click()
        page.wait_for_url("**/activity?request=req-42&kb=*")
        page.locator('[aria-label="Selected sync"]').wait_for()
        page.go_back()
        link.wait_for()
        assert page.get_by_role("searchbox", name="Filter sources by name").input_value() == "notes"
        page.wait_for_function("document.activeElement?.dataset.syncOrigin === 'notes'")
        assert len(starts) == 1
    finally:
        context.close()


def test_searchable_now_never_shows_before_the_watermark(browser: Any, region: dict) -> None:
    from pheasant.persistence import commit_fence

    answers: list[dict[str, Any]] = []

    def visibility(route: Any) -> None:
        real = route.fetch()
        body = real.json()
        seq = int(body["token"]["seq"])
        if len([a for a in answers if a["lie"]]) < LIES:
            lie = {**body, "visible": True, "state": "searchable", "timed_out": False}
            lie["watermark"] = {**(body.get("watermark") or {}), "seq": seq - 1}
            answers.append({"lie": True, "at": time.time() * 1000, "body": lie})
            route.fulfill(status=200, content_type="application/json", body=json.dumps(lie))
            return
        answers.append({"lie": False, "at": time.time() * 1000, "body": body})
        route.fulfill(response=real)

    context = browser.new_context()
    context.add_init_script(WATCH_STAGES)
    page = context.new_page()
    page.route("**/visibility/wait*", visibility)
    page.goto(f"{region['url']}/sources")
    sync = page.get_by_role("button", name="Sync", exact=True).first
    sync.wait_for(timeout=15_000)
    pressed = time.time() * 1000
    sync.click()
    page.wait_for_selector('.receipt[data-stage="received"]', timeout=5_000)
    page.wait_for_selector('.receipt[data-stage="searchable"]', timeout=60_000)
    stages = {entry["stage"]: entry for entry in page.evaluate("window.__stages")}
    context.close()

    received, searchable = stages["received"], stages["searchable"]
    source, _, seq = searchable["token"].rpartition(":")
    assert source == "notes" and int(seq) > 0
    # Received at once: the server's answer to the press, not the index.
    assert received["at"] - pressed < 2_000, received["at"] - pressed
    # Both lies were served, and the receipt held at Received through them.
    lies = [a for a in answers if a["lie"]]
    assert len(lies) == LIES
    assert searchable["at"] > max(a["at"] for a in lies)
    # It turned only after an answer that proved it reached the page...
    proofs = [
        a
        for a in answers
        if not a["lie"]
        and a["body"]["visible"]
        and (a["body"].get("watermark") or {}).get("seq", 0) >= int(seq)
    ]
    assert proofs, answers
    assert proofs[0]["at"] <= searchable["at"]
    # ...and the server's own watermark row passes the token.
    mark = commit_fence.watermark(region["state"], region["kb"], "notes")
    assert mark is not None and mark["seq"] >= int(seq)


def test_touch_shell_target_sizes(browser: Any, region: dict) -> None:
    context = browser.new_context(has_touch=True, is_mobile=True)
    try:
        page = context.new_page()
        page.goto(f"{region['url']}/sources")
        page.wait_for_selector(".appnav__link")
        for width in (320, 390, 768, 1440):
            page.set_viewport_size({"width": width, "height": 850})
            targets = page.locator(
                ".topbar :is(button,a,select):visible, .appnav :is(button,a):visible"
            ).evaluate_all("""nodes => nodes.map(n => {
                const r = n.getBoundingClientRect();
                return [n.className, r.width, r.height, r.left, r.right];
            })""")
            assert targets
            for name, w, h, left, right in targets:
                assert min(w, h) >= 44, (width, name, w, h)
                assert left >= -1 and right <= width + 1, (width, name, left, right)
    finally:
        context.close()
