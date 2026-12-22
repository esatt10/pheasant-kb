import os
import re
from pathlib import Path

import pytest

from tests.fake_realtime import serve, stop

DIST = Path(
    os.environ.get("PHEASANT_UI_DIST") or Path(__file__).resolve().parents[1] / "ui" / "dist"
)
FOLDERS = 3
FILES = 12
TOKEN = "builder-canvas-browser-token"


def _seed(root: Path) -> Path:
    corpus = root / "builder-guides"
    for folder in range(FOLDERS):
        directory = corpus / f"part-{folder}"
        directory.mkdir(parents=True)
        for index in range(FILES):
            (directory / f"note-{index:02}.md").write_bytes(
                f"# Note {folder}-{index}\n\nBuilder canvas seed text {folder} {index}.\n".encode()
            )
    return corpus


def _dismiss(page):
    cancel = page.get_by_role("button", name="Cancel", exact=True)
    if cancel.count() and cancel.first.is_visible():
        cancel.first.click()


def _open(page, name):
    label = page.locator("strong", has_text=re.compile(f"^{name}$"))
    card = page.locator(".builder-card", has=label)
    card.first.wait_for(timeout=15000)
    node = card.first.locator(".builder-node")
    if node.get_attribute("aria-expanded") != "true":
        node.click()
    page.wait_for_function(
        "(el) => el.getAttribute('aria-expanded') === 'true'",
        arg=node.element_handle(),
        timeout=15000,
    )


def _zoom(page):
    text = page.locator(".builder-zoom-pill output").first.inner_text()
    return int(re.sub(r"\D", "", text))


def _overlaps(page):
    return page.evaluate(
        """() => {
            const boxes = [...document.querySelectorAll('.builder-tree .builder-card')]
                .map(card => card.getBoundingClientRect());
            let count = 0;
            for (let i = 0; i < boxes.length; i++)
                for (let j = i + 1; j < boxes.length; j++) {
                    const a = boxes[i], b = boxes[j];
                    if (a.left < b.right - 0.5 && b.left < a.right - 0.5
                        && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5) count++;
                }
            return count;
        }"""
    )


def test_builder_canvas_layout(loaded_config, workspace_copy, monkeypatch):
    from pheasant.api.app import create_app

    required = os.environ.get("PHEASANT_REQUIRE_BROWSER") == "1"
    if not (DIST / "index.html").is_file():
        (pytest.fail if required else pytest.skip)("Build the web UI before running browser tests")
    if required:
        from playwright import sync_api
    else:
        sync_api = pytest.importorskip("playwright.sync_api")

    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    monkeypatch.setenv("PHEASANT_FLUID_PILOT", "1")
    monkeypatch.setenv("PHEASANT_API_TOKEN", TOKEN)
    loaded_config.security.api_auth.token_env = "PHEASANT_API_TOKEN"
    from pheasant.config.schema import PheasantConfig
    from pheasant.registry.source_registry import SourceRegistry

    corpus = _seed(workspace_copy)
    app = create_app(loaded_config)
    source = PheasantConfig.model_validate(
        {
            "sources": [
                {
                    "name": "guides",
                    "type": "markdown_folder",
                    "path": str(corpus),
                    "include": ["**/*.md"],
                    "sync": {"on_startup": False},
                }
            ]
        }
    ).sources[0]
    SourceRegistry(loaded_config, app.state.state).install(source.model_dump(mode="json"))
    result = app.state.engine.sync_source(source.name, "full")
    assert result.indexed_artifacts == FOLDERS * FILES
    server, thread, url = serve(app)
    try:
        with sync_api.sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except sync_api.Error as exc:
                (pytest.fail if required else pytest.skip)(f"Chromium unavailable: {exc}")
            try:
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                context.add_init_script(f"sessionStorage.setItem('pheasant.api.token', '{TOKEN}')")
                page = context.new_page()
                page.goto(f"{url}/builder")
                page.locator(".builder-card").first.wait_for(timeout=20000)
                _dismiss(page)

                header = page.locator(".builder-header").bounding_box()
                assert header["height"] <= 48
                assert page.locator(".builder-inspector").count() == 0
                share = page.evaluate(
                    """() => {
                        const box = (name) => document.querySelector(name).getBoundingClientRect();
                        const tree = box('.builder-tree');
                        const page = box('.knowledge-builder');
                        return (tree.width * tree.height) / (page.width * page.height);
                    }"""
                )
                assert share >= 0.85, share

                kb = page.locator(".builder-card[data-kind='kb'] .builder-node").first
                if kb.get_attribute("aria-expanded") != "true":
                    kb.click()
                _dismiss(page)
                _open(page, "guides")
                for folder in range(FOLDERS):
                    page.get_by_role("button", name="Fit", exact=True).click()
                    page.wait_for_timeout(300)
                    _open(page, f"part-{folder}")
                page.keyboard.press("Escape")
                page.get_by_role("button", name="Fit", exact=True).click()
                page.wait_for_timeout(400)
                assert _zoom(page) >= 60
                cards = page.evaluate(
                    """() => document.querySelectorAll('.builder-tree .builder-card').length
                        + [...document.querySelectorAll('.builder-collapsed')]
                            .map(chip => Number(chip.textContent.replace(/\\D/g, '')))
                            .reduce((sum, count) => sum + count, 0)"""
                )
                assert cards >= 40, cards

                page.get_by_role("button", name="Arrange canvas").click()
                page.wait_for_timeout(400)
                assert _overlaps(page) == 0

                styles = page.evaluate(
                    """() => [...document.querySelectorAll('.builder-tree .builder-links path')]
                        .map(path => ({
                        d: path.getAttribute('d') || '',
                        width: path.closest('g').getAttribute('stroke-width'),
                    }))"""
                )
                assert styles
                assert {style["width"] for style in styles} == {styles[0]["width"]}
                for style in styles:
                    commands = set(re.findall(r"[A-Za-z]", style["d"]))
                    assert commands <= {"M", "H", "V", "A"}, style["d"]
                    for radius in re.findall(r"A\s*([\d.]+)", style["d"]):
                        assert float(radius) == 8
            finally:
                browser.close()
    finally:
        stop(server, thread)
