from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pheasant.services import assistant
from tests.fake_realtime import serve, stop
from tests.test_findings_browser import SIZES, _fits
from tests.test_knowledge_gaps import _region
from tests.test_receipt_browser import browser  # noqa: F401

playwright_expect = pytest.importorskip("playwright.sync_api").expect
BUNDLE = Path(os.environ.get("PHEASANT_UI_DIST") or "missing")
QUESTION = "Which port does the web interface use?"


@pytest.fixture()
def region(tmp_path: Path) -> Iterator[dict[str, Any]]:
    if not list(BUNDLE.glob("assets/ScheduledPage*.js")):
        pytest.skip("build the UI first")
    made = _region(tmp_path)
    server, serving, url = serve(made["client"].app)
    try:
        yield {"url": url, "services": made["client"].app.state.services}
    finally:
        stop(server, serving)


def _seen(page: Any, name: str, size: tuple[int, int]) -> None:
    page.wait_for_timeout(250)
    _fits(page, name, size)


@pytest.mark.parametrize("size", SIZES)
def test_a_wrong_answer_is_corrected_in_the_chat_and_undone(browser, region, size):  # noqa: F811
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.set_default_timeout(12_000)
    page.goto(region["url"])
    box = page.get_by_label("Ask a question")

    def say(text: str) -> Any:
        box.fill(text)
        box.press("Enter")
        return page.locator(f'[data-turn="{text}"]').last

    question = QUESTION
    said = say(question)
    said.get_by_role("button", name="Mark unanswered").click()
    said.get_by_text("Marked unanswered.").wait_for()
    said.get_by_role("button", name="Undo", exact=True).click()
    said.get_by_role("button", name="Mark unanswered").click()
    said.get_by_text("Marked unanswered.").wait_for()
    _seen(page, "chat-marked", size)

    card = say("@agent That's wrong, it uses port 9911")
    card.get_by_role("heading", name="Check this correction").wait_for()
    _seen(page, "chat-correction", size)
    playwright_expect(card.get_by_role("button", name="Save correction")).to_be_in_viewport()
    card.get_by_role("button", name="Save correction").click()
    card.get_by_text("Saved: answers use this from now on.").wait_for()
    card.get_by_role("button", name="Ask again").click()
    again = page.locator(f'[data-turn="{question}"]').last
    again.get_by_text("9911").first.wait_for()

    page.goto(f"{region['url']}/gaps?view=corrections")
    page.get_by_text("it uses port 9911").wait_for()
    _seen(page, "log-corrections", size)
    page.get_by_role("button", name="Undo", exact=False).first.click()
    page.get_by_text("Undone. Given").wait_for()
    page.goto(f"{region['url']}/gaps?view=marks")
    page.get_by_role("button", name=f"Undo: {question}").click()
    page.get_by_text("Undone ").first.wait_for()
    _seen(page, "log-marks", size)

    page.goto(f"{region['url']}/sources?view=usage")
    page.get_by_text("Documents used", exact=True).first.wait_for()
    page.locator(".usage-chart__bar").first.wait_for()
    _seen(page, "sources-usage", size)
    page.locator(".sourceuse__name").first.click()
    page.get_by_role("columnheader", name="Document").wait_for()
    page.locator(".sourceuse__name").first.click()
    page.get_by_role("heading", name="Log").wait_for()
    _seen(page, "document-usage", size)
    page.close()


CITED = [
    {
        "title": "Launch plan for the second quarter",
        "site": "telamon.example.com",
        "type": "web_page",
    },
    {"title": "notes/a-very-long-folder-name/quarterly-review-of-everything.md"},
    {"title": "guide.md"},
]


@pytest.mark.parametrize("size", SIZES)
def test_source_chips_keep_their_buttons_on_one_line(browser, region, monkeypatch, size):  # noqa: F811
    real = assistant.answer

    def cited(*args: Any, **kwargs: Any) -> dict[str, Any]:
        found = real(*args, **kwargs)
        base = found["citations"][0]
        found["citations"] = [
            {**base, "index": at, "used": True, "relative_path": one["title"], **one}
            | ({"url": "https://telamon.example.com/plan"} if "site" in one else {})
            for at, one in enumerate(CITED, 1)
        ]
        return found

    monkeypatch.setattr(assistant, "answer", cited)
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.set_default_timeout(12_000)
    page.goto(region["url"])
    box = page.get_by_label("Ask a question")
    box.fill(QUESTION)
    box.press("Enter")
    page.locator(".source-chip-wrap").nth(2).wait_for()
    page.locator(".sources-strip").scroll_into_view_if_needed()
    _seen(page, "chat-chips", size)
    chips = page.locator(".source-chip-wrap").evaluate_all(
        "all => all.map(one => { const box = one.getBoundingClientRect(); return {"
        "height: box.height, right: box.right, left: box.left,"
        "tops: [...one.children].map(child => Math.round(child.getBoundingClientRect().top))}; })"
    )
    for chip in chips:
        assert len(set(chip["tops"])) == 1 and chip["height"] <= 48, chips
        assert chip["right"] <= size[0], chips
    if size[0] < 600:
        assert len({round(chip["right"] - chip["left"]) for chip in chips}) == 1, chips
        bar = page.locator(".chat__float").bounding_box()
        words = page.locator(".chat__scroll").bounding_box()
        assert bar["y"] + bar["height"] <= words["y"] + 1, "the buttons do not cover the answer"
    page.close()


STEPS = "We need a home for Q3, described, and then tidied away again"


@pytest.mark.parametrize("size", SIZES)
def test_one_message_is_done_in_steps_and_stops_before_a_removal(
    browser,  # noqa: F811
    region,
    monkeypatch,
    size,
):
    from pheasant.services import request_plan
    from tests.test_plain_requests import MADE, Judge, Model

    plan = [
        {**MADE},
        {"do": "set_description", "kb": "Q3 launch", "description": "Everything for the launch"},
        {"do": "remove", "kb": "Q3 launch"},
    ]
    model = Model()
    model.replies = [
        {"kind": "do", "steps": plan},
        {"kind": "ask", "ask": "Which one?", "options": ["Archive Q3 launch"]},
    ]
    monkeypatch.setattr(request_plan, "_model", lambda *_: model)
    monkeypatch.setattr(request_plan, "_decider", lambda *_: Judge(0.9))
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.set_default_timeout(15_000)
    page.goto(f"{region['url']}/agent")
    box = page.get_by_label("Tell the agent")

    def say(text: str) -> Any:
        box.fill(text)
        box.press("Enter")
        return page.locator(f'[data-turn="{text}"]').last

    said = say(STEPS)
    said.get_by_role("button", name="Do 2 steps").wait_for()
    card = said.get_by_role("region", name="3 steps")
    assert card.get_by_role("listitem").count() == 3
    _seen(page, "chat-steps", size)
    said.get_by_role("button", name="Do 2 steps").click()
    said.get_by_text("2 of 3 done").wait_for()
    said.get_by_text("is changed", exact=False).wait_for()
    said.get_by_role("button", name="Remove", exact=False).last.wait_for()
    assert said.get_by_role("button", name="Do 2 steps").count() == 0
    _seen(page, "chat-steps-stopped", size)
    asked = say("@agent put the old one away")
    asked.get_by_text("Which one?").wait_for()
    asked.get_by_role("button", name="Archive Q3 launch").wait_for()
    _seen(page, "chat-asks", size)
    page.close()
