import os
import re
import time
from pathlib import Path
from typing import Any

import pytest

from pheasant.registry.source_registry import SourceRegistry
from tests.conftest import seed_source
from tests.fake_realtime import serve, stop
from tests.test_composed_kb_reads import _doc

DIST = Path(
    os.environ.get("PHEASANT_UI_DIST") or Path(__file__).resolve().parents[1] / "ui" / "dist"
)
TOKEN = "builder-canvas-browser-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
WAIT = 20000


def _shot(page: Any, name: str) -> None:
    folder = os.environ.get("PHEASANT_SCREENSHOTS")
    if folder:
        page.screenshot(path=str(Path(folder) / f"{name}.png"))


def _count(client: Any, kb: str) -> int:
    listed = client.get("/knowledge-bases", headers=AUTH).json()["knowledge_bases"]
    return next(row["documents"] for row in listed if row["id"] == kb)


@pytest.fixture()
def region(loaded_config: Any, workspace_copy: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from fastapi.testclient import TestClient

    from pheasant.api.app import create_app
    from pheasant.config.schema import PheasantConfig
    from pheasant.services import kb_scope

    required = os.environ.get("PHEASANT_REQUIRE_BROWSER") == "1"
    if not (DIST / "index.html").is_file():
        (pytest.fail if required else pytest.skip)("Build the web UI before running browser tests")
    if not required:
        pytest.importorskip("playwright.sync_api")
    from playwright import sync_api

    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    monkeypatch.setenv("PHEASANT_FLUID_PILOT", "1")
    monkeypatch.setenv("PHEASANT_API_TOKEN", TOKEN)
    loaded_config.security.api_auth.token_env = "PHEASANT_API_TOKEN"
    loaded_config.knowledge_bases.enabled = True
    loaded_config.search.embeddings.enabled = True
    loaded_config.search.embeddings.provider = "stub"
    corpus = workspace_copy / "builder-guides"
    for folder in ("ops", "ops/deep", "people"):
        (corpus / folder).mkdir(parents=True, exist_ok=True)
        for index in range(3):
            topic = "rotate the signing key" if (folder, index) == ("ops/deep", 1) else "seed text"
            (corpus / folder / f"note-{index}.md").write_bytes(
                f"# Note {folder} {index}\n\nThis **guide** covers {topic}.\n".encode()
            )
    (corpus / "readme.txt").write_bytes(b"plain readme")
    app = create_app(loaded_config)
    source = PheasantConfig.model_validate(
        {
            "sources": [
                {
                    "name": "guides",
                    "type": "markdown_folder",
                    "path": str(corpus),
                    "include": ["**/*.md", "**/*.txt"],
                    "sync": {"on_startup": False},
                }
            ]
        }
    ).sources[0]
    SourceRegistry(loaded_config, app.state.state).install(source.model_dump(mode="json"))
    assert app.state.engine.sync_source("guides", "full").indexed_artifacts == 10
    client = TestClient(app)
    for kb in ("engineering", "delivery"):
        made = client.post("/knowledge-bases", headers=AUTH, json={"name": kb})
        assert made.status_code == 200, made.text
        seed_source(app.state.state, f"{kb}~docs", kb)
        for i in (1, 2):
            path = f"notes/{kb}-{i}.md"
            _doc(app.state.state, f"{kb}-{i}", f"{kb}~docs", path, f"# {kb} {i}\n\n{kb}note{i}")
    kb_scope.invalidate()
    server, thread, url = serve(app)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and _count(client, loaded_config.knowledge_base_id) < 15:
        time.sleep(0.5)
    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            yield {
                "url": url,
                "browser": browser,
                "client": client,
                "kb": loaded_config.knowledge_base_id,
                "expect": sync_api.expect,
            }
        finally:
            browser.close()
            stop(server, thread)
            app.state.engine.close()


def _page(region: dict[str, Any], **options: Any) -> tuple[Any, list[str]]:
    context = region["browser"].new_context(**options)
    context.add_init_script(f"sessionStorage.setItem('pheasant.api.token', '{TOKEN}')")
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    return page, errors


def _center(locator: Any) -> tuple[float, float]:
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def _draw(page: Any, kb: str, model: str) -> None:
    page.wait_for_timeout(300)
    x, y = _center(page.locator(f"[data-kb='{kb}'] .kb-card__port"))
    tx, ty = _center(page.locator(f"[data-model='{model}']"))
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move((x + tx) / 2, (y + ty) / 2, steps=5)
    page.mouse.move(tx, ty, steps=5)
    page.mouse.up()


def _files(region: dict[str, Any], kb: str) -> set[str]:
    found = region["client"].get(
        "/documents?limit=500",
        headers={
            **AUTH,
            "x-pheasant-knowledge-base": kb,
            "x-pheasant-capabilities": "composition_v1",
        },
    )
    assert found.status_code == 200, found.text
    return {row["path"] for row in found.json()["documents"]}


def _zoom(page: Any) -> int:
    return int(re.sub(r"\D", "", page.get_by_label("Zoom", exact=True).inner_text()))


def _transform(page: Any) -> str:
    return page.locator(".kb-canvas__world").evaluate("(el) => el.style.transform")


def test_drawing_choosing_saving_and_editing_a_knowledge_base(region: dict[str, Any]) -> None:
    expect, kb = region["expect"], region["kb"]
    page, errors = _page(region, viewport={"width": 1440, "height": 900})
    page.goto(f"{region['url']}/builder")
    expect(page.locator("[data-kb]")).to_have_count(3, timeout=WAIT)
    expect(page.get_by_role("heading", name="Workspace")).to_be_visible()
    cancel = page.get_by_role("button", name="Cancel", exact=True)
    if cancel.count() and cancel.first.is_visible():
        cancel.first.click()

    _draw(page, "engineering", "~new")
    _draw(page, kb, "~new")
    draft = page.locator("[data-model='~new']")
    expect(draft.locator(".kb-card__row")).to_have_count(2)
    expect(draft).to_contain_text("17 files")
    expect(page.locator("[data-wire]")).to_have_count(2)
    pane = page.locator(".kb-pane")
    pane.get_by_role("textbox", name="Name").fill("Launch Plan")
    expect(pane).to_contain_text("Saved as launch-plan")

    page.locator(f"[data-kb='{kb}'] .kb-card__body").click()
    tree = page.get_by_role("tree")
    tree.get_by_text("guides", exact=True).click(timeout=WAIT)
    expect(tree.get_by_text("people", exact=True)).to_be_visible(timeout=WAIT)
    tree.get_by_label("Include people").click()
    expect(draft).to_contain_text("14 files")
    expect(draft).to_contain_text("everything except 1 folder")
    tree.get_by_text("people", exact=True).click()
    tree.get_by_text("note-1.md", exact=True).click()
    viewer = page.locator(".kb-viewer")
    expect(viewer.get_by_role("heading", name="Note people 1")).to_be_visible(timeout=WAIT)
    expect(viewer.locator("strong", has_text="guide")).to_be_visible()
    expect(viewer.get_by_role("button", name="Ask")).to_have_count(0)
    assert _zoom(page) > 60
    _shot(page, "builder-desktop-file")
    viewer.get_by_role("button", name="Close file").click()

    find = pane.get_by_role("searchbox")
    find.fill("*.txt")
    expect(pane).to_contain_text("1 matching")
    pane.get_by_label("Include every match").click()
    expect(draft).to_contain_text("13 files")
    find.fill("")
    pane.get_by_role("radio", name="Meaning").click()
    pane.get_by_role("searchbox").fill("rotate the signing key")
    pane.get_by_role("button", name="Search").click()
    first = pane.locator(".kb-row--hit").first
    expect(first).to_contain_text("ops/deep/note-1.md", timeout=WAIT)
    first.get_by_role("checkbox").click()
    expect(draft).to_contain_text("12 files")
    _shot(page, "builder-desktop-meaning")

    page.locator("[data-model='~new'] .kb-card__head").click()
    pane.get_by_role("button", name="Build knowledge base").click()
    expect(page.get_by_text("Built launch-plan with 12 files")).to_be_visible(timeout=WAIT)
    held = _files(region, "launch-plan")
    assert len(held) == 12
    assert {"notes/engineering-1.md", "ops/note-1.md", "ops/deep/note-0.md"} <= held
    assert not held & {"people/note-1.md", "ops/deep/note-1.md", "readme.txt"}

    built = page.locator("[data-model='launch-plan']")
    _draw(page, "delivery", "launch-plan")
    expect(built).to_contain_text("Unsaved changes")
    built.get_by_role("button", name="Disconnect engineering").click()
    expect(built.locator(".kb-card__row")).to_have_count(2)
    pane.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("launch-plan now holds 12 files")).to_be_visible(timeout=WAIT)
    now = _files(region, "launch-plan")
    assert {"notes/delivery-1.md", "notes/delivery-2.md"} <= now
    assert not any("engineering" in path for path in now)
    _shot(page, "builder-desktop-workspace")

    page.goto(f"{region['url']}/builder?built=launch-plan")
    expect(page.get_by_role("heading", name="launch-plan").first).to_be_visible(timeout=WAIT)
    expect(page.locator("[data-kb]")).to_have_count(2)
    expect(page.locator("[data-model]")).to_have_count(1)
    expect(built).to_contain_text("12 files", timeout=WAIT)
    expect(built).to_contain_text("Built knowledge base")
    _shot(page, "builder-desktop-one")
    page.on("dialog", lambda dialog: dialog.accept())
    page.locator(".kb-pane").get_by_role("button", name="Delete").click()
    expect(page.get_by_text("Deleted launch-plan")).to_be_visible(timeout=WAIT)
    expect(page.locator("[data-kb]")).to_have_count(3)
    assert errors == []


def test_the_wheel_zooms_and_holding_the_right_button_pans(region: dict[str, Any]) -> None:
    expect = region["expect"]
    page, errors = _page(region, viewport={"width": 1440, "height": 900})
    page.goto(f"{region['url']}/builder")
    card = page.locator("[data-kb='engineering']")
    expect(card).to_be_visible(timeout=WAIT)
    before = _zoom(page)
    x, y = _center(card)
    page.mouse.move(x, y)
    page.mouse.wheel(0, 300)
    page.wait_for_timeout(200)
    assert _zoom(page) < before
    zoomed = _center(card)
    assert abs(zoomed[0] - x) < 3 and abs(zoomed[1] - y) < 3
    page.mouse.wheel(0, -500)
    page.wait_for_timeout(200)
    assert _zoom(page) > before

    page.get_by_role("button", name="Fit", exact=True).click()
    start = _center(card)
    page.mouse.move(*start)
    page.mouse.down(button="right")
    page.mouse.move(start[0] + 90, start[1] + 60, steps=6)
    page.mouse.up(button="right")
    moved = _center(card)
    assert abs(moved[0] - start[0] - 90) < 2 and abs(moved[1] - start[1] - 60) < 2
    prevented = page.locator(".kb-canvas").evaluate(
        "(el) => !el.dispatchEvent("
        "new MouseEvent('contextmenu', {bubbles: true, cancelable: true}))"
    )
    assert prevented

    world = _transform(page)
    page.mouse.move(*moved)
    page.mouse.down()
    page.mouse.move(moved[0] + 40, moved[1] + 110, steps=6)
    page.mouse.up()
    assert _transform(page) == world
    dropped = _center(card)
    assert abs(dropped[1] - moved[1] - 110) < 3
    page.wait_for_timeout(1200)
    page.reload()
    expect(card).to_be_visible(timeout=WAIT)
    saved = card.evaluate("(el) => el.style.top")
    page.get_by_role("button", name="Arrange").click()
    page.wait_for_timeout(200)
    assert card.evaluate("(el) => el.style.top") != saved
    assert errors == []


def test_a_phone_walks_folders_instead_of_a_canvas(region: dict[str, Any]) -> None:
    expect, kb = region["expect"], region["kb"]
    page, errors = _page(
        region, viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
    )
    page.goto(f"{region['url']}/builder")
    bases = page.get_by_role("list", name="Knowledge bases")
    expect(bases.get_by_role("listitem")).to_have_count(3, timeout=WAIT)
    assert page.locator(".kb-canvas").count() == 0
    _shot(page, "builder-phone-bases")
    bases.get_by_label("Include engineering").tap()
    bases.locator("li").nth(0).locator(".kb-row__name").tap()
    expect(page.get_by_text("guides", exact=True)).to_be_visible(timeout=WAIT)
    page.get_by_text("guides", exact=True).tap()
    page.get_by_label("Include ops").tap()
    page.get_by_text("ops", exact=True).tap()
    expect(page.get_by_text("deep", exact=True)).to_be_visible()
    _shot(page, "builder-phone-folder")
    page.get_by_text("note-1.md", exact=True).tap()
    expect(page.get_by_role("heading", name="Note ops 1")).to_be_visible(timeout=WAIT)
    _shot(page, "builder-phone-file")
    page.get_by_role("button", name="Close file").tap()
    expect(page.get_by_text("8 files from 2 KBs")).to_be_visible(timeout=WAIT)
    page.get_by_role("button", name="Review and save").tap()
    page.get_by_role("textbox", name="Name").fill("Pocket")
    _shot(page, "builder-phone-save")
    page.get_by_role("button", name="Build knowledge base").tap()
    expect(page.get_by_text("Built pocket with 8 files")).to_be_visible(timeout=WAIT)
    assert len(_files(region, "pocket")) == 8 and kb
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0
    assert errors == []


def test_a_built_knowledge_base_saves_draws_and_shows_its_graph(region: dict[str, Any]) -> None:
    expect, client = region["expect"], region["client"]
    body = {
        "id": "launch",
        "origins": [region["kb"], "engineering"],
        "expected": 0,
        "idempotency_key": "k",
    }
    plan = client.post("/scope-plans/union", headers=AUTH, json=body).json()
    saved = client.post(
        f"/scope-plans/{plan['plan_id']}/apply",
        headers=AUTH,
        json={**plan["apply_body"], "preview_token": plan["token"]},
    )
    assert saved.status_code == 200, saved.text
    page, errors = _page(region, viewport={"width": 1440, "height": 900})
    page.context.add_init_script("localStorage.setItem('pheasant.knowledge-base', 'launch')")
    refused: list[str] = []
    page.on(
        "response",
        lambda answer: (
            refused.append(f"{answer.status} {answer.request.method} {answer.url}")
            if answer.status >= 400
            else None
        ),
    )
    page.goto(region["url"])
    box = page.get_by_role("textbox", name="Ask a question")
    box.fill("How do I rotate the signing key?")
    box.press("Enter")
    actions = page.get_by_role("group", name="This answer")
    expect(actions).to_be_visible(timeout=WAIT)
    expect(actions.get_by_role("button", name="Watch")).to_have_count(0)
    actions.get_by_role("button", name="Draw a diagram").click()
    expect(page.locator(".msg__visual")).to_be_visible(timeout=WAIT)
    actions.get_by_role("button", name="Save as report").click()
    expect(actions.get_by_role("button", name="Saved")).to_be_visible(timeout=WAIT)
    expect(page.get_by_text("is a composed knowledge base")).to_have_count(0)
    _shot(page, "built-kb-ask")
    page.goto(f"{region['url']}/graph")
    expect(page.locator(".graph-canvas-shell canvas").first).to_be_visible(timeout=WAIT)
    page.wait_for_timeout(2500)
    _shot(page, "built-kb-graph")
    expect(page.get_by_text("is a composed knowledge base")).to_have_count(0)
    assert refused == []
    assert [error for error in errors if "sandboxed" not in error] == []
