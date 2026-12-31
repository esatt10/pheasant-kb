# ruff: noqa: F811
from __future__ import annotations

import json
import os
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from pheasant.services import action_sets, page_tabs, request_plan
from tests.test_chat_agent_browser import region  # noqa: F401
from tests.test_findings_browser import _fits
from tests.test_plain_requests import Judge, Model
from tests.test_receipt_browser import browser  # noqa: F401

expect = pytest.importorskip("playwright.sync_api").expect
SHOTS = os.environ.get("PHEASANT_SCREENSHOT_DIR")
WIDE = (1440, 900)
PHONES = [(390, 844), (320, 568)]
SIZES = [WIDE, *PHONES]
SOURCE = "pheasant-repo"
ROUTES = {
    "/": "Ask",
    "/sources": "Sources",
    "/graph": "Graph",
    "/builder": "Builder",
    "/workspace": "Knowledge bases",
    "/wiki": "Wiki",
    "/artifacts": "Artifacts",
    "/watches": "Watches",
    "/schedules": "Scheduled",
    "/gaps": "Knowledge gaps",
    "/evaluation": "Quality",
    "/tuning": "Tuning",
    "/activity": "Activity",
    "/admin": "Admin",
    "/gtm": "GTM",
    "/captures": "Captures",
    "/trail": "Trail",
    "/ai-history": "AI history",
    "/workplace": "Slack and Teams",
}


def _open(browser: Any, region: dict[str, Any], path: str, size: tuple[int, int]) -> Any:
    page = browser.new_page(viewport={"width": size[0], "height": size[1]}, has_touch=size[0] < 600)
    page.set_default_timeout(15_000)
    page.goto(f"{region['url']}{path}")
    return page


def _button(page: Any) -> Any:
    return page.get_by_role("button", name="Agent window")


def _popup(page: Any) -> Any:
    _button(page).click()
    page.get_by_label("Tell the agent").wait_for()
    return page.locator(".agentpop")


def _seen(page: Any, name: str, size: tuple[int, int]) -> None:
    page.wait_for_timeout(250)
    _fits(page, name, size)
    if SHOTS:
        page.screenshot(path=str(Path(SHOTS) / f"{name}-{size[0]}.png"))


def _inside(page: Any, popup: Any, size: tuple[int, int]) -> dict[str, float]:
    page.evaluate(
        "Promise.all(document.getAnimations()"
        ".filter((one) => Number.isFinite(one.effect.getComputedTiming().endTime))"
        ".map((one) => one.finished))"
    )
    panel = popup.locator(".agentpop__panel, .sheet").bounding_box()
    assert panel["x"] >= 0 and panel["x"] + panel["width"] <= size[0] + 0.5
    assert panel["y"] >= 0 and panel["y"] + panel["height"] <= size[1] + 0.5
    box = page.get_by_label("Tell the agent").bounding_box()
    assert box["y"] + box["height"] <= size[1], "the box to write in is on the screen"
    return panel


def _chips(page: Any) -> list[str]:
    return page.locator(".agentpop__name").all_inner_texts()


def test_page_1_the_popup_opens_on_every_tab_but_agent(browser, region):
    page = browser.new_page(viewport={"width": WIDE[0], "height": WIDE[1]})
    page.set_default_timeout(15_000)
    failures: list[str] = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    known = {one.label for one in page_tabs.tabs().values()}
    for path, label in ROUTES.items():
        if label not in known and label in {"GTM", "Slack and Teams"}:
            continue
        page.goto(f"{region['url']}{path}")
        with page.expect_response(lambda one: one.url.endswith("/agent/talk")) as told:
            popup = _popup(page)
        looks = told.value.json()["page"]
        assert looks["label"] == label, path
        popup.get_by_role("group", name="You can press").get_by_role("button").first.wait_for()
        _inside(page, popup, WIDE)
    page.goto(f"{region['url']}/agent")
    page.get_by_role("heading", name="What should I do?").wait_for()
    assert _button(page).count() == 0
    assert failures == []
    page.close()


@pytest.mark.parametrize("size", SIZES)
def test_ask_answers_at_once_and_only_a_request_for_the_agent_starts_it(browser, region, size):
    page = _open(browser, region, "/", size)
    calls: list[str] = []
    page.on(
        "request",
        lambda one: calls.append(one.url) if "/agent/talk" in one.url else None,
    )
    box = page.get_by_label("Ask a question")
    for text in ("What is the architecture?", "Pause architecture-notes"):
        box.fill(text)
        with page.expect_request(lambda one: "/assistant/chat" in one.url):
            box.press("Enter")
        page.get_by_role("button", name="Send", exact=True).wait_for()
    assert calls == [], "a question went through the agent first"
    box.fill("@agent My tasks")
    with page.expect_request(lambda one: "/agent/talk" in one.url):
        box.press("Enter")
    page.get_by_role("button", name="Send", exact=True).wait_for()
    popup = _popup(page)
    popup.get_by_role("group", name="You can press").get_by_role("button").first.wait_for()
    panel = _inside(page, popup, size)
    if size[0] > 860:
        send = page.locator(".chat .composer__send").last.bounding_box()
        assert panel["y"] + panel["height"] <= send["y"], "the window leaves Ask's box usable"
    _seen(page, "ask-agent-window", size)
    page.close()


@pytest.mark.parametrize("size", SIZES)
def test_the_opening_buttons_in_ask_use_the_agent_window(browser, region, size):
    page = _open(browser, region, "/", size)
    page.get_by_role("button", name="Most used sources").click()
    popup = page.locator(".agentpop")
    popup.locator('[data-turn="Most used sources"]').wait_for()
    assert page.locator('.chat [data-turn="Most used sources"]').count() == 0
    page.close()


@pytest.mark.parametrize("size", SIZES)
def test_ui_1_the_page_stays_usable_and_escape_gives_the_focus_back(browser, region, size):
    page = _open(browser, region, "/sources", size)
    page.get_by_role("heading", name="Your sources", exact=False).wait_for()
    popup = _popup(page)
    expect(page.get_by_label("Tell the agent")).to_be_focused()
    popup.get_by_role("group", name="You can press").wait_for()
    panel = _inside(page, popup, size)
    if size == WIDE:
        assert panel["width"] <= 440
        page.get_by_label("Filter sources by name").fill("pheasant")
        page.get_by_role("cell", name=SOURCE, exact=False).first.wait_for()
        assert page.locator("tr[data-item]").count() == 1
    else:
        assert abs(panel["y"] + panel["height"] - size[1]) <= 1, "a sheet from the bottom"
        assert abs(panel["width"] - size[0]) <= 1
        small = popup.evaluate(
            "(host) => [...host.querySelectorAll('button, a')].filter((one) => {"
            " const box = one.getBoundingClientRect();"
            " return box.width && !one.closest('.visually-hidden')"
            " && (box.height < 43.5 || box.width < 43.5); })"
            ".map((one) => one.getAttribute('aria-label') || one.textContent)"
        )
        assert small == []
    _seen(page, "popup-open", size)
    page.get_by_label("Tell the agent").focus()
    page.keyboard.press("Escape")
    popup.wait_for(state="detached")
    expect(_button(page)).to_be_focused()
    page.close()


def test_page_2_only_kinds_and_ids_leave_the_browser(browser, region):
    page = _open(browser, region, "/sources", WIDE)
    sent: list[dict[str, Any]] = []

    def note(request: Any) -> None:
        if request.url.endswith("/agent/talk"):
            sent.append(json.loads(request.post_data)["page"])

    page.on("request", note)
    popup = _popup(page)
    page.get_by_label(f"Pick {SOURCE} for the agent").check(force=True)
    popup.get_by_text(SOURCE, exact=True).wait_for()
    popup.get_by_role("button", name="Pause it").wait_for()
    assert _chips(page)[1:] == [SOURCE]
    assert sent[-1]["picked"] == [{"kind": "source", "id": SOURCE}]
    for one in sent:
        assert set(one) <= {"tab", "knowledge_base", "open", "picked"}
        assert len(json.dumps(one).encode()) <= 2_048
        for item in (*one.get("open", ()), *one.get("picked", ())):
            assert set(item) == {"kind", "id"}
    popup.get_by_role("button", name=f"Leave out {SOURCE}").click()
    popup.get_by_role("button", name="Read what failed again").wait_for()
    expect(page.get_by_label(f"Pick {SOURCE} for the agent")).not_to_be_checked()
    box = page.get_by_label("Tell the agent")
    box.fill("My tasks")
    with page.expect_request(lambda one: one.url.endswith("/agent/talk")):
        box.press("Enter")
    assert "picked" not in sent[-1]
    page.close()


@pytest.mark.parametrize("size", SIZES)
def test_a_press_changes_the_picked_row_and_marks_it(browser, region, size):
    page = _open(browser, region, "/sources", size)
    popup = _popup(page)
    page.get_by_label(f"Pick {SOURCE} for the agent").check(force=True)
    popup.get_by_role("button", name="Pause it").click()
    card = popup.get_by_role("region", name=f"Pause syncing {SOURCE}")
    card.get_by_role("button", name="Pause", exact=True).wait_for()
    _seen(page, "popup-card", size)
    card.get_by_role("button", name="Pause", exact=True).click()
    card.get_by_text("syncing is paused", exact=False).wait_for()
    row = page.locator(f'[data-item="source/{SOURCE}"]')
    page.wait_for_function(
        '(key) => getComputedStyle(document.querySelector(`[data-item="${key}"]`)).boxShadow'
        " !== 'none'",
        arg=f"source/{SOURCE}",
    )
    _seen(page, "popup-done", size)
    card.get_by_role("button", name="Undo all").click()
    card.get_by_text("1 step is undone", exact=False).wait_for()
    assert row.count() == 1
    page.close()


def test_page_4_a_question_looks_in_the_open_item_and_one_press_asks_everything(browser, region):
    page = _open(browser, region, "/sources", WIDE)
    popup = _popup(page)
    page.get_by_label("Pick architecture-notes for the agent").check(force=True)
    popup.get_by_role("button", name="Pause it").wait_for()
    box = page.get_by_label("Tell the agent")
    box.fill("What is the architecture?")
    with page.expect_request(lambda one: one.url.endswith("/assistant/chat/stream")) as asked:
        box.press("Enter")
    body = json.loads(asked.value.post_data)
    assert body["source_names"] == ["architecture-notes"]
    popup.get_by_text("I looked only in architecture-notes.").wait_for()
    _seen(page, "popup-answer", WIDE)
    with page.expect_request(lambda one: one.url.endswith("/assistant/chat/stream")) as whole:
        popup.get_by_role("button", name="Ask the whole knowledge base").click()
    assert not json.loads(whole.value.post_data).get("source_names")
    popup.get_by_role("link", name="Open in Agent").click()
    page.locator('[data-turn="What is the architecture?"]').wait_for()
    page.close()


def test_the_conversation_stays_while_the_chips_follow_the_tab(browser, region):
    page = _open(browser, region, "/sources", WIDE)
    popup = _popup(page)
    page.get_by_label(f"Pick {SOURCE} for the agent").check(force=True)
    popup.get_by_role("button", name="Pause it").click()
    popup.locator(".steplist").wait_for()
    nav = page.get_by_role("navigation", name="Main", exact=True)
    nav.get_by_role("link", name="Artifacts").click()
    popup.get_by_role("button", name="Write a report").wait_for()
    assert SOURCE not in _chips(page)
    assert popup.locator(".steplist").count() == 1
    page.keyboard.press("Control+k")
    bar = page.get_by_role("dialog", name="Command bar").get_by_role("combobox")
    bar.fill("tidy up the reports")
    page.get_by_role("option", name="Tell the agent", exact=False).click()
    expect(page.get_by_label("Tell the agent")).to_have_value("tidy up the reports")
    page.close()


@pytest.mark.parametrize("size", [WIDE, PHONES[0]])
def test_a_set_is_made_run_changed_and_put_away(browser, region, size):
    page = _open(browser, region, "/agent?view=sets", size)
    page.get_by_role("heading", name="Ready to use", exact=False).wait_for()
    page.get_by_role("button", name="Make a set").click()
    page.get_by_label("Name", exact=False).first.fill("Calm it down")
    page.get_by_label("What step 1 does").select_option("pause_source")
    page.get_by_label("Fill source from").select_option("source")
    expect(page.get_by_label("Source", exact=True)).to_have_value("{source}")
    _seen(page, "set-editor", size)
    page.get_by_role("button", name="Save the set").click()
    card = page.locator(".setcard", has_text="Calm it down")
    card.wait_for()
    _seen(page, "sets", size)
    [held] = [
        one
        for one in action_sets.listing(region["services"])["sets"]
        if one["name"] == "Calm it down"
    ]
    assert held["steps"][0]["values"] == {"source": "{source}"} and held["tab"] == "sources"

    page.goto(f"{region['url']}/sources")
    popup = _popup(page)
    page.get_by_label(f"Pick {SOURCE} for the agent").check(force=True)
    popup.get_by_role("button", name="Calm it down").click()
    popup.get_by_role("button", name="Pause", exact=True).click()
    popup.get_by_text("syncing is paused", exact=False).wait_for()

    page.goto(f"{region['url']}/agent?view=sets")
    card = page.locator(".setcard", has_text="Calm it down")
    card.get_by_role("button", name="Edit").click()
    page.get_by_label("What it is for").fill("Stops reading it")
    page.get_by_role("button", name="Save a new version").click()
    card.get_by_text("Stops reading it").wait_for()
    card.get_by_text("Share, versions and more").click()
    card.get_by_role("button", name="Go back to it").wait_for()
    _seen(page, "set-more", size)
    card.get_by_role("button", name="Put it away").click()
    card.wait_for(state="detached")
    page.close()


def test_a_tab_that_nobody_described_still_gets_the_popup(browser, region, monkeypatch):
    known = dict(page_tabs.tabs())
    known.pop("captures")
    monkeypatch.setattr(page_tabs, "tabs", lambda: known)
    page = _open(browser, region, "/captures", WIDE)
    popup = _popup(page)
    page.wait_for_function("() => document.querySelectorAll('.agentpop__chip').length === 1")
    assert popup.get_by_role("group", name="You can press").count() == 0
    page.close()


def test_a_list_of_steps_runs_live_and_one_unclear_step_never_drops_the_rest(
    browser, region, monkeypatch
):
    model = Model()
    model.replies = [
        {
            "kind": "do",
            "steps": [
                {"do": "pause_source", "source": SOURCE},
                {"do": "pause_source", "source": "architecture"},
                {"do": "create", "name": "Calm base", "visibility": "owner"},
            ],
        }
    ]
    monkeypatch.setattr(request_plan, "_model", lambda *_: model)
    monkeypatch.setattr(request_plan, "_decider", lambda *_: Judge(0.9))
    services = region["services"]
    services.config.agents = replace(services.config.agents, enabled=True)
    page = _open(browser, region, "/sources", WIDE)
    popup = _popup(page)
    box = page.get_by_label("Tell the agent")
    box.fill("Pause the repo and the notes, and make a calm base")
    box.press("Enter")
    card = popup.get_by_role("region", name="3 steps")
    card.get_by_role("button", name="architecture-notes").wait_for()
    _seen(page, "popup-unclear", WIDE)
    card.get_by_role("button", name="architecture-notes").click()
    popup.get_by_role("button", name="Do 3 steps").click()
    popup.get_by_text("All done").wait_for()
    popup.get_by_role("button", name="Save as a set").click()
    popup.get_by_label("Name of the set").fill("Calm all")
    popup.get_by_role("button", name="Save it").click()
    popup.get_by_text("Say “Run Calm all”", exact=False).wait_for()
    _seen(page, "popup-saved-set", WIDE)
    page.close()


def test_an_approval_link_shows_every_step_and_one_press_does_them(browser, region):
    services = region["services"]
    services.config.agents = replace(services.config.agents, enabled=True)
    page = _open(browser, region, "/agent", WIDE)
    steps = [
        {"do": "create", "name": name, "visibility": "owner"} for name in ("Link one", "Link two")
    ]
    reply = page.request.post(f"{region['url']}/agent/talk", data={"text": "Make", "steps": steps})
    [card] = reply.json()["parts"]
    page.goto(f"{region['url']}/agent?approval={card['approval']}")
    shown = page.get_by_role("region", name="2 steps")
    expect(shown.locator(".steplist__step", has_text="Create a knowledge base")).to_have_count(2)
    _seen(page, "approval-list", WIDE)
    page.get_by_role("button", name="Do 2 steps").click()
    page.get_by_text("All done").wait_for()
    page.close()


class Slow:
    last_failure = None

    def __init__(self, reply: dict[str, Any]) -> None:
        self.said, self.rest = json.dumps(reply), threading.Event()

    def try_complete(self, _system: str, _prompt: str, on_delta: Any = None, **_: Any) -> str:
        half = self.said.index("}, {") + 1
        on_delta(self.said[:half])
        self.rest.wait(15)
        on_delta(self.said[half:])
        return self.said


def test_the_first_step_is_read_while_the_rest_is_planned(browser, region, monkeypatch):
    steps = [{"do": "sync_source", "source": SOURCE}, {"do": "pause_source", "source": SOURCE}]
    model = Slow({"kind": "do", "steps": steps})
    monkeypatch.setattr(request_plan, "_model", lambda *_: model)
    monkeypatch.setattr(request_plan, "_decider", lambda *_: Judge(0.9))
    services = region["services"]
    before = services.config.agents
    services.config.agents = replace(before, enabled=True, first_step_early=True)
    page = _open(browser, region, "/sources", WIDE)
    popup = _popup(page)
    popup.get_by_role("group", name="You can press").get_by_role("button").first.wait_for()
    box = page.get_by_label("Tell the agent")
    box.fill("Read the repo again, then pause it")
    box.press("Enter")
    early = popup.get_by_role("list", name="Steps so far")
    early.get_by_text(SOURCE, exact=False).wait_for()
    assert early.get_by_role("listitem").count() == 1
    assert popup.get_by_role("button", name="Do 2 steps").count() == 0
    _seen(page, "popup-first-step", WIDE)
    model.rest.set()
    popup.get_by_role("region", name="2 steps").wait_for()
    services.config.agents = before
    page.close()
