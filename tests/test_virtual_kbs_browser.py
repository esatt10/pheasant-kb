from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

from tests.fake_realtime import serve, stop
from tests.test_composed_kb_browser import _region, _sign_in
from tests.test_receipt_browser import browser  # noqa: F401

pytestmark = pytest.mark.module_database
SIZES = [(320, 640), (390, 844), (1440, 900)]
LONG = (
    "Create a virtual knowledge base named development, then copy the sources from "
    "pheasant-kb and pheasant-stack-kb into_it_without_changing_the_original_knowledge_bases"
)
REPLY = {
    "scope": "workspace",
    "knowledge_base": None,
    "intent": "ask",
    "text": LONG,
    "suggestions": [],
    "parts": [
        {"type": "text", "text": f"Which one? `{'x' * 90}` {LONG}", "tone": "plain"},
        {"type": "choices", "options": [{"label": LONG, "say": LONG}, {"label": "No", "say": "n"}]},
        {"type": "facts", "title": "Held", "rows": [{"label": "l" * 60, "value": "v" * 80}]},
        {"type": "link", "label": f"See {LONG}", "to": "/schedules"},
        {
            "type": "action",
            "action": {"do": "remove"},
            "title": "Remove " + "long-name-" * 9,
            "rows": [{"label": "Reads", "value": "another-long-name-" * 6}],
            "warnings": [LONG],
            "danger": True,
            "confirm": LONG,
            "code": "a" * 24,
        },
    ],
}
OUTSIDE = """() => [...document.querySelectorAll('.talk__reply *')].filter((one) => {
  const at = one.getBoundingClientRect();
  if (!at.width || at.left >= -1 && at.right <= innerWidth + 1) return false;
  for (let up = one.parentElement; up; up = up.parentElement)
    if (['auto', 'scroll'].includes(getComputedStyle(up).overflowX)
        && !up.matches('.chat__scroll')) return false;
  return true;
}).map((one) => one.className || one.tagName)"""


@pytest.fixture(scope="module")
def running(_module_database, tmp_path_factory) -> Iterator[tuple[Any, str]]:
    with pytest.MonkeyPatch.context() as patch:
        held = _region(tmp_path_factory.mktemp("region"), patch)
        server, serving, url = serve(held.app)
        try:
            yield held, url
        finally:
            stop(server, serving)


def _page(browser: Any, running: Any, size: tuple[int, int]) -> tuple[Any, Any]:  # noqa: F811
    held, url = running
    context = browser.new_context(
        viewport={"width": size[0], "height": size[1]}, has_touch=size[0] < 860
    )
    _sign_in(context, "shared", held, url, "engineering")
    return context, context.new_page()


def _shot(page: Any, name: str) -> None:
    if folder := os.environ.get("PHEASANT_SCREENSHOT_DIR"):
        page.screenshot(path=f"{folder}/{name}.png")


@pytest.mark.parametrize("size", SIZES)
def test_long_words_and_names_wrap_inside_the_agent(browser, running, size):  # noqa: F811
    context, page = _page(browser, running, size)
    page.route("**/agent/talk", lambda route: route.fulfill(json=REPLY))
    page.goto(f"{running[1]}/agent")
    box = page.locator(".composer textarea")
    box.fill("make one")
    box.press("Enter")
    page.get_by_role("button", name="No", exact=True).wait_for()
    assert page.evaluate(OUTSIDE) == []
    for name in (".talk__choices .btn", ".fixcard__actions .btn"):
        for button in page.locator(name).all():
            inner = button.evaluate("(one) => [one.scrollWidth, one.clientWidth]")
            assert inner[0] <= inner[1] + 1, (name, inner)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.locator(".talk__choices").last.scroll_into_view_if_needed()
    _shot(page, f"agent-long-{size[0]}")
    context.close()


@pytest.mark.parametrize("size", SIZES)
def test_a_virtual_one_is_listed_and_deleted_in_admin_and_by_the_agent(browser, running, size):  # noqa: F811
    held, url = running
    names = [f"admin-dev-{size[0]}", f"agent-dev-{size[0]}"]
    for name in names:
        assert held.compose("shared", name).status_code == 200
    context, page = _page(browser, running, size)
    page.on("dialog", lambda dialog: dialog.accept())
    page.goto(f"{url}/admin?tab=fleet")
    listed = page.get_by_role("region", name="Virtual knowledge bases")
    delete = listed.get_by_role("button", name=f"Delete {names[0]}")
    delete.wait_for()
    assert "Reads engineering, delivery" in listed.inner_text()
    delete.scroll_into_view_if_needed()
    _shot(page, f"admin-virtual-{size[0]}")
    delete.click()
    delete.wait_for(state="detached")
    assert listed.get_by_text(names[1]).count() == 1

    page.goto(f"{url}/agent")
    box = page.locator(".composer textarea")
    box.fill(f"Remove the {names[1]} kb")
    box.press("Enter")
    page.get_by_role("heading", name=f"Remove {names[1]}").wait_for()
    _shot(page, f"agent-remove-virtual-{size[0]}")
    page.get_by_role("button", name="Remove it").click()
    page.get_by_text(f"{names[1]} is removed").wait_for()
    context.close()
    left = held.state.rows("SELECT id FROM fluid_heads WHERE id = ANY(?::text[])", (names,))
    assert left == []
