from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.fake_realtime import serve, stop

DIST = Path(
    os.environ.get("PHEASANT_UI_DIST") or Path(__file__).resolve().parents[1] / "ui" / "dist"
)
SHOTS = os.environ.get("PHEASANT_SCREENSHOT_DIR")
TOKEN = "shell-test-token"
PHONES = [(390, 664), (320, 568)]

BOXES = """() => {
    const seen = [];
    const wanted = '.graph-page__canvas button, .graph-page__canvas a, .graph-status__chip,'
        + ' .graph-depth__value';
    for (const el of document.querySelectorAll(wanted)) {
        const box = el.getBoundingClientRect();
        if (!box.width || !box.height || getComputedStyle(el).visibility === 'hidden') continue;
        if (el.closest('.visually-hidden')) continue;
        seen.push({name: el.getAttribute('aria-label') || el.textContent.trim(),
            x: box.x, y: box.y, r: box.right, b: box.bottom, button: el.matches('button, a')});
    }
    const shell = document.querySelector('.graph-canvas-shell').getBoundingClientRect();
    const top = document.querySelector('.topbar').getBoundingClientRect().bottom;
    const bottom = document.querySelector('nav.appnav').getBoundingClientRect().top;
    return {seen, canvas: shell.width * shell.height, area: innerWidth * (bottom - top),
        chrome: innerHeight - (bottom - top)};
}"""


VIEW = """() => {
    const cy = [...document.querySelectorAll('.graph-canvas-shell div')]
        .find((el) => el._cyreg)._cyreg.cy;
    return {zoom: cy.zoom(), ...cy.pan()};
}"""


def _touch(page, start, end, steps=8):
    client = page.context.new_cdp_session(page)

    def send(kind, points):
        client.send(
            "Input.dispatchTouchEvent",
            {
                "type": kind,
                "touchPoints": [{"x": x, "y": y, "id": n} for n, (x, y) in enumerate(points)],
            },
        )

    send("touchStart", start)
    for step in range(1, steps + 1):
        send(
            "touchMove",
            [
                (a[0] + (b[0] - a[0]) * step / steps, a[1] + (b[1] - a[1]) * step / steps)
                for a, b in zip(start, end, strict=True)
            ],
        )
        page.wait_for_timeout(16)
    send("touchEnd", [])
    page.wait_for_timeout(120)


def _shot(page, name):
    if SHOTS:
        page.wait_for_timeout(400)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _overlaps(boxes):
    return [
        (a["name"], b["name"])
        for at, a in enumerate(boxes)
        for b in boxes[at + 1 :]
        if min(a["r"], b["r"]) - max(a["x"], b["x"]) > 0.5
        and min(a["b"], b["b"]) - max(a["y"], b["y"]) > 0.5
    ]


def _signed_in(page):
    page.add_init_script(f"sessionStorage.setItem('pheasant.api.token', '{TOKEN}')")
    return page


def _phone(browser, width, height):
    return _signed_in(
        browser.new_page(
            viewport={"width": width, "height": height},
            is_mobile=True,
            has_touch=True,
            device_scale_factor=2,
        )
    )


@pytest.fixture(scope="module")
def chromium():
    required = os.environ.get("PHEASANT_REQUIRE_BROWSER") == "1"
    give_up = pytest.fail if required else pytest.skip
    if not (DIST / "index.html").is_file():
        give_up("Build the web UI before running browser tests")
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except sync_api.Error as exc:
            give_up(f"Chromium unavailable: {exc}")
        yield browser, sync_api.expect
        browser.close()


@pytest.fixture()
def region(loaded_config, monkeypatch):
    from pheasant.api.app import create_app

    monkeypatch.setenv("PHEASANT_API_TOKEN", TOKEN)
    loaded_config.security.api_auth.token_env = "PHEASANT_API_TOKEN"

    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    app = create_app(loaded_config)
    app.state.engine.sync_all("incremental")
    server, thread, url = serve(app)
    try:
        yield url
    finally:
        stop(server, thread)
        app.state.engine.close()


@pytest.mark.parametrize(("width", "height"), PHONES)
def test_the_graph_fills_a_phone_and_no_control_covers_another(chromium, region, width, height):
    browser, expect = chromium
    page = _phone(browser, width, height)
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    try:
        page.goto(f"{region}/graph")
        page.locator(".graph-canvas-shell canvas").first.wait_for()
        expect(page.locator(".graph-busy")).to_have_count(0, timeout=15000)
        _shot(page, f"graph-{width}x{height}")
        layout = page.evaluate(BOXES)
        assert layout["canvas"] >= 0.65 * layout["area"], layout
        assert layout["chrome"] <= 100, layout["chrome"]
        assert _overlaps(layout["seen"]) == []
        for box in layout["seen"]:
            assert box["x"] >= 0 and box["r"] <= width, box
            if box["button"]:
                assert box["r"] - box["x"] >= 44 and box["b"] - box["y"] >= 44, box
        for name in (
            "Find a node",
            "Layout",
            "Legend and node types",
            "One layer more",
            "Show the whole graph",
            "Fit to view",
        ):
            expect(page.get_by_role("button", name=name, exact=True)).to_be_visible()

        before = page.evaluate(VIEW)
        _touch(page, [(60, 200)], [(110, 240)])
        panned = page.evaluate(VIEW)
        assert abs(panned["x"] - before["x"] - 50) < 12 and abs(panned["y"] - before["y"] - 40) < 12
        _touch(page, [(120, 260), (170, 260)], [(70, 260), (220, 260)])
        assert page.evaluate(VIEW)["zoom"] > before["zoom"] * 1.5
        page.get_by_role("button", name="Fit to view").tap()
        page.wait_for_timeout(400)

        for name in ("Find a node", "Layout", "Legend and node types"):
            page.get_by_role("button", name=name, exact=True).tap()
            expect(page.get_by_role("dialog", name=name)).to_be_visible()
            _shot(page, f"graph-{name.split()[0].lower()}-{width}")
            page.get_by_role("button", name=name, exact=True).tap()
            expect(page.get_by_role("dialog", name=name)).to_have_count(0)

        page.get_by_role("button", name="Diagnostics, path and node").tap()
        sheet = page.get_by_role("region", name="graph details")
        expect(sheet).to_be_visible()
        expect(sheet.get_by_role("tab", name="Path")).to_be_visible()
        expect(sheet.get_by_text("Edges/node")).to_be_visible(timeout=15000)
        page.wait_for_timeout(250)
        half = sheet.bounding_box()
        assert _overlaps(page.evaluate(BOXES)["seen"][:3]) == []
        _shot(page, f"graph-sheet-{width}")
        page.mouse.move(width / 2, half["y"] + 12)
        page.mouse.down()
        page.mouse.move(width / 2, half["y"] - half["height"] * 0.7, steps=6)
        page.mouse.up()
        page.wait_for_timeout(250)
        full = sheet.bounding_box()
        assert full["height"] > half["height"] * 1.6
        page.mouse.move(width / 2, full["y"] + 12)
        page.mouse.down()
        page.mouse.move(width / 2, height - 60, steps=6)
        page.mouse.up()
        expect(sheet).to_have_count(0)
        assert errors == []
    finally:
        page.close()


def test_a_node_tap_opens_the_sheet_and_the_graph_never_reads_as_empty_while_loading(
    chromium, region
):
    browser, expect = chromium
    page = _phone(browser, 390, 664)
    held = []
    try:
        page.route("**/graph/slice**", lambda route: held.append(route))
        page.goto(f"{region}/graph?from=ask&mode=canvas&union=a&q=hello")
        expect(page.get_by_role("status", name="Loading the graph")).to_be_visible()
        expect(page.locator(".graph-status__chip")).to_contain_text("loading")
        body = page.locator(".graph-page").inner_text()
        assert "0 nodes" not in body and "Nothing within" not in body
        expect(page.get_by_role("button", name="Canvas", exact=True)).to_have_count(0)
        for route in held:
            route.continue_()
        held.clear()
        page.unroute("**/graph/slice**")
        page.locator(".graph-canvas-shell canvas").first.wait_for()
        assert page.url.endswith("/graph?from=ask")
        expect(page.get_by_role("button", name="Back to Ask")).to_be_visible()

        page.get_by_role("button", name="Find a node").tap()
        page.get_by_role("textbox", name="Node name").fill("m")
        found = page.locator(".graph-find__results button").first
        label = found.locator(".graph-find__label").inner_text()
        found.tap()
        sheet = page.get_by_role("region", name="graph details")
        expect(sheet.get_by_role("tab", name="Node")).to_have_attribute("aria-selected", "true")
        expect(page.locator(".graph-status__chip")).to_contain_text(label)
        _shot(page, "graph-node-390")
    finally:
        page.close()


def test_only_real_queued_syncs_are_called_queued(chromium, region):
    browser, expect = chromium
    page = _phone(browser, 390, 664)

    def item(kind, number, **more):
        return {
            "id": f"{kind}:{number}",
            "kind": kind,
            "label": f"{kind} {number}",
            "source": f"docs-{number}",
            "targets": [],
            "state": "waiting",
            "outcome": None,
            "active": True,
            "retry": False,
            "lapsed": False,
            "waiting_seconds": None,
            "progress": {},
            "sources": [],
            "files": [],
            "failed_files": 0,
            **more,
        }

    rows = [item("capture:browser_job", n) for n in range(29)]

    def answer(route):
        if route.request.resource_type == "document":
            route.continue_()
        elif "/activity/stream" in route.request.url:
            route.fulfill(status=503, json={"detail": "no stream"})
        else:
            route.fulfill(json={"items": rows, "counts": {}, "states": []})

    try:
        page.route("**/activity**", answer)
        page.goto(f"{region}/graph")
        badge = page.locator(".appnav__badge")
        expect(badge).to_have_text("29", timeout=15000)
        expect(page.locator(".region-banner")).to_have_count(0)
        covered = page.evaluate(
            """() => {
                const badge = document.querySelector('.appnav__badge').getBoundingClientRect();
                const icon = badge && document.querySelector('.appnav__badge')
                    .closest('.appnav__icon').querySelector('svg').getBoundingClientRect();
                const w = Math.max(0, Math.min(badge.right, icon.right)
                    - Math.max(badge.left, icon.left));
                const h = Math.max(0, Math.min(badge.bottom, icon.bottom)
                    - Math.max(badge.top, icon.top));
                return w * h / (icon.width * icon.height);
            }"""
        )
        assert covered < 0.25, covered
        _shot(page, "badge-390")

        rows.append(item("sync", 1, waiting_seconds=42))
        banner = page.locator(".region-banner")
        expect(banner).to_contain_text("Sync of docs-1 queued for 42s", timeout=20000)
        assert banner.bounding_box()["height"] <= 48
        _shot(page, "queued-390")
        banner.get_by_role("button", name="Dismiss").tap()
        expect(banner).to_have_count(0)
        rows.append(item("sync", 2, waiting_seconds=5))
        expect(banner).to_contain_text("2 syncs queued", timeout=20000)
    finally:
        page.close()


def test_returning_to_a_page_shows_it_at_once_and_the_builder_opens_its_workspace(chromium, region):
    browser, expect = chromium
    page = _signed_in(browser.new_page(viewport={"width": 1280, "height": 800}))
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    refused: list[str] = []
    page.on("response", lambda answer: refused.append(answer.url) if answer.status == 401 else None)
    try:
        page.goto(f"{region}/sources")
        row = page.get_by_role("button", name="More for ").first
        row.wait_for()

        page.wait_for_timeout(1500)
        assert refused == []
        main = page.get_by_role("navigation", name="Main", exact=True)
        main.get_by_role("link", name="Graph").click()
        page.locator(".graph-canvas-shell canvas").first.wait_for()
        _shot(page, "graph-1280")
        stalled = []
        page.route("**/sources", lambda route: stalled.append(route))
        main.get_by_role("link", name="Sources").click()
        expect(row).to_be_visible(timeout=1500)
        for route in stalled:
            route.continue_()
        page.unroute("**/sources")

        assert main.get_by_role("link", name="Private boards").count() == 0
        main.get_by_role("link", name="Knowledge Builder").click()
        expect(page.get_by_role("heading", name="Workspace")).to_be_visible(timeout=20000)
        expect(page.get_by_text("verified person required")).to_have_count(0)
        page.wait_for_timeout(800)
        _shot(page, "builder-1280")
        page.goto(f"{region}/boards")
        page.wait_for_url(f"{region}/builder")
        expect(main.get_by_role("link", name="Knowledge Builder")).to_have_attribute(
            "aria-current", "page"
        )
        assert errors == []
    finally:
        page.close()


ROOM = """() => {
  const box = (selector) => document.querySelector(selector)?.getBoundingClientRect();
  const pane = box('.browser');
  const file = box('.viewer__content');
  const shown = [...document.querySelectorAll('.browser button, .browser a, .browser input')]
    .filter((element) => !element.closest('.browser__crumbs, .viewer__crumbs'))
    .map((element) => ({
      name: element.textContent || element.ariaLabel,
      box: element.getBoundingClientRect(),
    }))
    .filter((entry) => entry.box.width)
    .map((entry) => ({ name: entry.name, x: entry.box.x, r: entry.box.right }));
  return {
    share: file && pane ? file.height / pane.height : 0,
    wide: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    out: shown.filter((entry) => entry.x < -0.5 || entry.r > window.innerWidth + 0.5),
  };
}"""


@pytest.mark.parametrize(("width", "height"), PHONES)
def test_a_file_fills_a_phone_and_every_action_fits_the_page(chromium, region, width, height):
    browser, expect = chromium
    page = _phone(browser, width, height)
    page.set_default_timeout(10000)
    try:
        page.goto(region)
        page.get_by_role("button", name="Taxonomy", exact=True).tap()
        page.locator(".source-card .source-item__select", has_text="pheasant-repo").tap()
        page.locator(".browser-row", has_text="pheasant").first.tap()
        page.locator(".browser-row", has_text=".py").first.wait_for()
        _shot(page, f"folder-{width}")
        page.get_by_role("button", name="Folder actions").tap()
        expect(page.get_by_role("button", name="Remove folder")).to_be_visible()
        _shot(page, f"folder-open-{width}")
        layout = page.evaluate(ROOM)
        assert layout["wide"] <= 0 and layout["out"] == [], layout
        page.get_by_role("button", name="Folder actions").tap()
        expect(page.get_by_role("button", name="Remove folder")).to_be_hidden()

        page.locator(".browser-row", has_text=".py").first.tap()
        page.locator(".viewer__content").wait_for()
        _shot(page, f"file-{width}")
        layout = page.evaluate(ROOM)
        assert layout["share"] >= (0.7 if height > 600 else 0.6), layout
        assert layout["wide"] <= 0 and layout["out"] == [], layout
        remove = page.locator(".viewer__acts").get_by_role("button", name="Remove")
        expect(remove).to_be_hidden()
        page.get_by_role("button", name="File details and actions").tap()
        expect(remove).to_be_visible()
        _shot(page, f"file-open-{width}")
        layout = page.evaluate(ROOM)
        assert layout["wide"] <= 0 and layout["out"] == [], layout
        assert layout["share"] >= 0.25, layout
        page.get_by_role("button", name="File details and actions").tap()
        page.get_by_role("button", name="Close file").tap()
        expect(page.locator(".viewer")).to_have_count(0)
    finally:
        page.close()
