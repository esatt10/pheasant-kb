import os
from pathlib import Path

import pytest

from tests.fake_realtime import serve, stop

DIST = Path(
    os.environ.get("PHEASANT_UI_DIST") or Path(__file__).resolve().parents[1] / "ui" / "dist"
)
SHOTS = os.environ.get("PHEASANT_SCREENSHOT_DIR")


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
        chat = page.get_by_role("button", name="Back to chat")
        tab = page.get_by_role("button", name="Taxonomy", exact=True)
        sync_api.expect(page.locator(".composer textarea")).to_be_visible()
        sync_api.expect(page.locator(".notebook").get_by_role("tab")).to_have_count(0)
        tab.tap()
        taxonomy = page.get_by_role("region", name="Source browser")
        _card(page, "architecture-notes").locator(".source-item__select").tap()
        sync_api.expect(taxonomy.get_by_role("navigation", name="Folder")).to_contain_text(
            "architecture-notes"
        )
        chat.tap()
        sync_api.expect(taxonomy).to_have_count(0)
        tab.tap()
        sync_api.expect(taxonomy.get_by_role("navigation", name="Folder")).to_contain_text(
            "architecture-notes"
        )
    finally:
        page.close()


def _card(page, source):
    return page.locator(f'.source-card[data-source="{source}"]')


def _shot(page, name):
    if SHOTS:
        page.wait_for_timeout(400)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _asked(page, question):
    with page.expect_request("**/assistant/chat/stream") as sent:
        page.locator(".composer textarea").fill(question)
        page.locator(".composer textarea").press("Enter")
    body = sent.value.post_data_json
    page.locator(".composer__stop").wait_for(state="hidden", timeout=60000)
    page.locator(".thinking").wait_for(state="hidden", timeout=60000)
    return {key: body.get(key) for key in ("source_name", "source_names", "path_prefix")}


def _check_source_scope(browser, url, sync_api, width, height):
    expect = sync_api.expect
    phone = width < 860
    page = browser.new_page(
        viewport={"width": width, "height": height}, is_mobile=phone, has_touch=phone
    )
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))

    def chat():
        if phone:
            page.get_by_role("button", name="Back to chat").tap()

    def taxonomy():
        if phone:
            page.locator(".chat__float").get_by_role("button", name="Taxonomy").tap()

    try:
        page.goto(url)
        taxonomy()
        notes, repo = _card(page, "architecture-notes"), _card(page, "pheasant-repo")
        said = page.get_by_role("group", name="What is asked")
        crumbs = page.get_by_role("navigation", name="Folder")
        expect(notes.locator(".source-item__count")).to_contain_text("doc")
        expect(notes.locator(".source-item__count")).not_to_contain_text("—")
        expect(notes.locator(".source-dot")).to_be_visible()
        expect(said).to_contain_text("Asking every source.")
        _shot(page, f"sources-{width}")

        ask_notes = page.get_by_role("checkbox", name="Ask architecture-notes")
        ask_repo = page.get_by_role("checkbox", name="Ask pheasant-repo")
        ask_notes.check()
        ask_repo.check()
        expect(notes).to_be_visible()
        expect(crumbs).to_have_text("All sources")
        expect(said).to_contain_text("Asking 2 of")
        _shot(page, f"selected-{width}")

        notes.locator(".source-item__select").click()
        expect(crumbs).to_contain_text("architecture-notes")
        if phone:
            page.get_by_role("button", name="Folder actions").tap()
        expect(page.get_by_role("button", name="Search only this source")).to_be_visible()
        _shot(page, f"folder-{width}")
        chat()
        if phone:
            expect(page.get_by_role("button", name="Taxonomy, asking 2 sources")).to_contain_text(
                "2 sources"
            )
            page.get_by_role("button", name="Answer settings").tap()
        pill = page.locator(".scope-pill__open")
        expect(pill).to_have_text("scoped to 2 sources: architecture-notes, pheasant-repo")
        _shot(page, f"chat-{width}")
        if phone:
            page.keyboard.press("Escape")
            expect(pill).to_have_count(0)
        assert _asked(page, "What is asked?") == {
            "source_name": None,
            "source_names": ["architecture-notes", "pheasant-repo"],
            "path_prefix": None,
        }
        if phone:
            page.get_by_role("button", name="Answer settings").tap()
        pill.click()
        expect(notes).to_be_visible()
        expect(crumbs).to_have_text("All sources")
        expect(ask_notes).to_be_checked()

        expect(page.get_by_role("dialog", name="Answer settings")).to_have_count(0)
        said.get_by_role("button", name="Clear").click()
        expect(said).to_contain_text("Asking every source.")
        expect(ask_notes).not_to_be_checked()
        page.get_by_role("textbox", name="Filter sources").fill("architecture")
        expect(repo).to_have_count(0)
        said.get_by_role("button", name="Select 1 shown").click()
        expect(ask_notes).to_be_checked()
        page.get_by_role("textbox", name="Filter sources").fill("")
        expect(ask_repo).not_to_be_checked()
        said.get_by_role("button", name="Select all").click()
        expect(ask_repo).to_be_checked()
        if phone:
            box = ask_notes.bounding_box()
            name = notes.locator(".source-item__top").bounding_box()
            assert box["x"] + box["width"] <= name["x"]
        else:
            page.get_by_role("button", name="Full Screen").click()
            expect(page.locator(".composer textarea")).to_be_hidden()
            _shot(page, f"full-{width}")
            page.get_by_role("button", name="Restore").click()
            expect(page.locator(".composer textarea")).to_be_visible()
        assert not errors, errors
    finally:
        page.close()


FLOATS = """() => {
    const lit = getComputedStyle(document.querySelector('.composer textarea'));
    const buttons = [...document.querySelectorAll('.chat__float button, .composer button')]
        .filter((b) => b.getClientRects().length);
    return {
        font: parseFloat(lit.fontSize),
        small: buttons.map((b) => [b.getAttribute('aria-label'), b.getBoundingClientRect()])
            .filter(([name, r]) => !name || r.width < 43.5 || r.height < 43.5)
            .map(([name, r]) => `${name} ${r.width}x${r.height}`),
        wide: document.documentElement.scrollWidth,
    };
}"""


def _message_share(page):
    main = page.locator("#main").bounding_box()
    messages = page.locator(".chat__scroll").bounding_box()
    return messages["height"] / main["height"]


def _check_phone_chat(browser, url, sync_api):
    expect = sync_api.expect
    for width, height in [(390, 664), (390, 844), (320, 568)]:
        page = browser.new_page(
            viewport={"width": width, "height": height}, is_mobile=True, has_touch=True
        )
        page.route("**/knowledge-bases", _two_knowledge_bases)
        try:
            page.goto(url)
            box = page.locator(".composer textarea")
            expect(box).to_be_visible()
            page.locator(".chat-empty").wait_for()
            share = _message_share(page)
            assert share >= 0.65, (width, height, share)
            measured = page.evaluate(FLOATS)
            assert measured["font"] >= 16 and not measured["small"], measured
            assert measured["wide"] <= width, measured
            _shot(page, f"phone-empty-{width}x{height}")

            _asked(page, "What is the sync engine architecture?")
            _asked(page, "And what does the repository hold?")
            assert _message_share(page) >= 0.65
            last = page.locator(".chat__scroll > *").last
            scroll = page.locator(".chat__scroll")
            float_box = page.locator(".chat__float").bounding_box()
            asked = last.locator(".msg__bubble").first
            page.wait_for_timeout(800)
            assert asked.bounding_box()["y"] >= float_box["y"] + float_box["height"] - 1
            _shot(page, f"phone-chat-{width}x{height}")
            scroll.evaluate("(element) => { element.scrollTop = element.scrollHeight; }")
            page.wait_for_timeout(300)
            end = last.bounding_box()
            area = scroll.bounding_box()
            assert end["y"] + end["height"] <= area["y"] + area["height"] + 1

            page.get_by_role("button", name="Answer settings").tap()
            sheet = page.get_by_role("dialog", name="Answer settings")
            expect(sheet).to_be_visible()
            for control in ("Answer length", "Web research for this answer"):
                expect(sheet.get_by_label(control)).to_be_visible()
            expect(sheet.get_by_role("button", name="Workflow:")).to_be_visible()
            sheet.get_by_label("Answer length").select_option("short")
            sheet.locator("summary", has_text="several knowledge bases").tap()
            _shot(page, f"phone-sheet-{width}x{height}")
            sheet_box = sheet.bounding_box()
            assert sheet_box["y"] >= 0 and sheet_box["y"] + sheet_box["height"] <= height + 1
            sheet.get_by_role("button", name="Close answer settings").tap()
            expect(page.get_by_role("button", name="Answer settings, changed")).to_be_visible()

            box.fill("one\ntwo\nthree\nfour")
            grown = box.bounding_box()["height"]
            box.fill("one")
            assert grown > box.bounding_box()["height"] + 40

            keyboard = round(height * 0.42)
            page.evaluate(
                """(open) => {
                    const viewport = window.visualViewport;
                    Object.defineProperty(viewport, 'height', {configurable: true, value: open});
                    viewport.dispatchEvent(new Event('resize'));
                }""",
                height - keyboard,
            )
            page.wait_for_timeout(200)
            composer = page.locator(".composer").bounding_box()
            assert composer["y"] + composer["height"] <= height - keyboard
            assert composer["y"] > float_box["y"] + float_box["height"]
            _shot(page, f"phone-keyboard-{width}x{height}")
        finally:
            page.close()


def _two_knowledge_bases(route):
    if route.request.resource_type == "document":
        route.continue_()
        return
    answer = route.fetch()
    body = answer.json()
    rows = body.get("knowledge_bases") or []
    if rows:
        body["knowledge_bases"] = [*rows, {**rows[0], "id": "second", "name": "second"}]
    route.fulfill(response=answer, json=body)


def _check_folder_scope(browser, url, sync_api):
    expect = sync_api.expect
    page = browser.new_page(viewport={"width": 1440, "height": 960})
    try:
        page.goto(url)
        page.get_by_role("checkbox", name="Ask architecture-notes").check()
        _card(page, "pheasant-repo").locator(".source-item__select").click()
        page.locator(".browser-row--folder").first.click()
        page.get_by_role("button", name="Search this folder").click()
        page.locator(".scope-pill__open").click()
        box = page.get_by_role("checkbox", name="Ask pheasant-repo")
        assert box.evaluate("(element) => element.indeterminate")
        expect(page.get_by_role("checkbox", name="Ask architecture-notes")).not_to_be_checked()
        expect(page.get_by_role("group", name="What is asked")).to_contain_text(
            "Asking only the folder pheasant-repo/"
        )
        _shot(page, "folder-scope-1440")
        asked = _asked(page, "And in this folder?")
        assert asked["source_name"] == "pheasant-repo" and asked["path_prefix"]
        box.click()
        expect(box).to_be_checked()
        expect(page.locator(".scope-pill__open")).to_have_text("scoped to pheasant-repo")
        assert _asked(page, "And everywhere in it?")["path_prefix"] is None
    finally:
        page.close()


def _check_source_sync(browser, url, sync_api):
    expect = sync_api.expect
    page = browser.new_page(viewport={"width": 1440, "height": 960})
    try:
        page.goto(url)
        notes = _card(page, "architecture-notes")
        page.evaluate(
            """() => {
                window.__states = [];
                new MutationObserver(() => {
                    const card = document.querySelector('[data-source="architecture-notes"]');
                    const state = card && card.dataset.syncState;
                    if (state && window.__states.at(-1) !== state) window.__states.push(state);
                }).observe(document, {subtree: true, childList: true, attributes: true});
            }"""
        )
        notes.get_by_role("button", name="Sync architecture-notes").click()
        expect(notes).to_have_attribute("data-sync-state", "done", timeout=120000)
        states = page.evaluate("() => window.__states")
        assert {"queued", "running"} & set(states), states
        expect(notes).to_contain_text("synced")
        _shot(page, "synced-1440")

        failed = _card(page, "failed-import")
        failed.get_by_role("button", name="Sync failed-import").click()
        expect(failed).to_have_attribute("data-sync-state", "failed", timeout=120000)
        _shot(page, "failed-1440")

        page.get_by_role("button", name="+ Add").click()
        dialog = page.locator(".modal")
        expect(dialog.get_by_role("heading", name="Add a source")).to_be_visible()
        _shot(page, "add-1440")
        dialog.get_by_role("button", name="Close").click()
    finally:
        page.close()


def _check_reader(browser, url, sync_api):
    page = browser.new_page(viewport={"width": 1440, "height": 960})

    def reader(route):
        answer = route.fetch()
        body = answer.json()
        body["permissions"] = ["knowledge.use"]
        route.fulfill(response=answer, json=body)

    try:
        page.route("**/auth/me", reader)
        page.goto(url)
        notes = _card(page, "architecture-notes")
        sync_api.expect(notes).to_be_visible()
        sync_api.expect(notes.locator('[data-permission="sources.manage"]')).to_be_hidden()
        sync_api.expect(page.get_by_text("+ Add", exact=True)).to_be_hidden()
        page.get_by_role("checkbox", name="Ask architecture-notes").check()
        sync_api.expect(page.locator(".scope-pill__open")).to_have_text(
            "scoped to architecture-notes"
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
        composer = page.locator(".composer textarea")
        sync_api.expect(page.locator('[data-tile="sources"]')).to_have_count(0)
        sync_api.expect(composer).to_be_visible()

        page.locator('[data-panel-tab="node"]').click()
        sync_api.expect(taxonomy).to_have_count(0)
        page.get_by_role("button", name="Taxonomy", exact=True).click()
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


@pytest.fixture()
def region(loaded_config, monkeypatch, tmp_path):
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
    app.state.engine.sync_all("incremental")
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
                yield playwright, browser, url, sync_api
            finally:
                browser.close()
    finally:
        stop(server, thread)


def test_source_actions_fit_above_the_phone_navigation(region):
    playwright, browser, url, sync_api = region
    _check_menu(browser, url, sync_api)
    _check_mobile_taxonomy_switch(browser, url, sync_api)
    _check_empty_source_removal(browser, url, sync_api)
    if Path(playwright.webkit.executable_path).is_file():
        webkit = playwright.webkit.launch()
        try:
            _check_menu(webkit, url, sync_api)
        finally:
            webkit.close()


def test_sources_are_chosen_in_the_taxonomy(region):
    _, browser, url, sync_api = region
    for width, height in [(1440, 960), (1024, 768), (390, 844)]:
        _check_source_scope(browser, url, sync_api, width, height)
    _check_folder_scope(browser, url, sync_api)
    _check_reader(browser, url, sync_api)


def test_a_source_syncs_from_its_card(region):
    _, browser, url, sync_api = region
    _check_source_sync(browser, url, sync_api)


def test_a_phone_gives_the_page_to_the_messages(region):
    _, browser, url, sync_api = region
    _check_phone_chat(browser, url, sync_api)
