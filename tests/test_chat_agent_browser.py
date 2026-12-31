from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pheasant.api.app import create_app
from pheasant.persistence import prepared as store
from pheasant.services import agent_settings, assistant, prepared
from tests.fake_realtime import serve, stop
from tests.test_findings_browser import SIZES, _fits
from tests.test_receipt_browser import browser  # noqa: F401

playwright_expect = pytest.importorskip("playwright.sync_api").expect
BUNDLE = Path(os.environ.get("PHEASANT_UI_DIST") or "missing")


@pytest.fixture()
def region(loaded_config: Any) -> Iterator[dict[str, Any]]:
    if not list(BUNDLE.glob("assets/ScheduledPage*.js")):
        pytest.skip("build the UI first")
    loaded_config.agents = replace(loaded_config.agents, enabled=True)
    loaded_config.sync.scheduler.enabled = False
    app = create_app(loaded_config)
    for source in loaded_config.sources:
        app.state.services.engine.sync_source(source.name, "incremental")
    server, serving, url = serve(app)
    try:
        yield {"url": url, "services": app.state.services}
    finally:
        stop(server, serving)


@pytest.mark.parametrize("size", SIZES)
def test_switching_on_counts_for_a_day_before_it_may_run(browser, region, size):  # noqa: F811
    services = region["services"]
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(f"{region['url']}/agent?view=settings")
    page.wait_for_url("**/schedules?view=agent")
    assert page.get_by_role("button", name="Let it run").count() == 0
    page.get_by_role("button", name="Start one day of counting").click()
    start = page.get_by_role("button", name="Let it run")
    start.wait_for()
    assert start.is_disabled()
    limit = page.get_by_label("Dollars for one prepared item")
    limit.fill("0.1")
    with page.expect_response(
        lambda sent: sent.url.endswith("/agent/settings") and sent.request.method == "PUT"
    ) as saved:
        page.get_by_role("button", name="Save limits").click()
    assert saved.value.status == 200
    assert agent_settings.rules(services).item_limit == 0.1
    page.evaluate("() => document.querySelector('h1').scrollIntoView()")
    _fits(page, "agent-settings", size)

    early = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    agent_settings._store(services, {"counting_since": early}, "ana")
    page.reload()
    page.get_by_role("button", name="Let it run").click()
    page.get_by_role("heading", name="For everyone: running").wait_for()
    assert agent_settings.describe(services)["mode"] == "running"
    page.close()


ASK = "Every weekday at 8, tell me what changed in the restart notes"
SAID = (
    "It restarts at **05:30** [1].\n\n| Day | Time |\n|---|---|\n| Mon | 05:30 |\n\n"
    '```yaml\nrestart: "05:30"\n```'
)


@pytest.mark.parametrize("size", SIZES)
def test_a_person_talks_to_the_agent(browser, region, monkeypatch, size):  # noqa: F811
    services = region["services"]
    services.config.agents = replace(services.config.agents, schedules_enabled=True)
    monkeypatch.setattr(prepared, "_installed", lambda: True)
    monkeypatch.setattr(prepared, "held_back", lambda *_a: False)
    real = assistant.answer
    monkeypatch.setattr(assistant, "answer", lambda *a, **k: {**real(*a, **k), "answer": SAID})
    agent_settings._store(services, {"mode": "running"}, "ana")
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(f"{region['url']}/?say=status")
    box = page.get_by_label("Ask a question")
    playwright_expect(box).to_have_value("status")
    assert page.url.rstrip("/") == region["url"].rstrip("/")

    def say(text: str) -> Any:
        box.fill(text)
        box.press("Enter")
        return page.locator(f'[data-turn="{text}"]').last

    say("@agent turn on").get_by_text("watching what changes").wait_for()
    said = say("When does it restart?")
    said.get_by_role("cell", name="05:30").wait_for()
    assert said.locator("pre code").count() == 1
    card = say(f"@agent {ASK}")
    card.get_by_text("Every weekday at 8:00 AM").first.wait_for()
    _fits(page, "agent-talk", size)
    card.get_by_role("button", name="Save", exact=True).click()
    card.get_by_text("Saved. It starts by itself").wait_for()
    assert card.get_by_role("button", name="Save", exact=True).count() == 0
    tasks = say("@agent Show my tasks")
    tasks.get_by_text("what changed in the restart notes", exact=False).first.wait_for()

    wanted = prepared.Prepared(
        "anonymous", "finding_look", "f-1", "1", "A page changed", "Look at it", "You use it"
    )
    prepared.put(services, wanted, store.READY)
    ready = say("@agent What's ready?")
    ready.get_by_text("A page changed").first.wait_for()
    _fits(page, "agent-ready", size)
    ready.get_by_role("button", name="Not useful").click()
    ready.get_by_text("Closed as not useful: A page changed").wait_for()
    spent = say("@agent status").get_by_text("Spent this week")
    spent.wait_for()
    page.wait_for_timeout(300)
    shown = page.locator(".chat__scroll").bounding_box()
    at = spent.bounding_box()
    assert at["y"] + at["height"] <= shown["y"] + shown["height"], "the newest reply is in view"
    _fits(page, "agent-status", size)
    page.reload()
    page.get_by_label("Ask a question").wait_for()
    assert page.locator('[data-turn="status"]').count() == 0
    page.close()


def _seen(page: Any, name: str, size: tuple[int, int]) -> None:
    page.wait_for_timeout(250)
    _fits(page, name, size)


def _add(services: Any, name: str) -> str:
    from pheasant.services import knowledge_bases

    return knowledge_bases.create(services, knowledge_bases.CreateRequest(name=name))["id"]


@pytest.mark.parametrize("size", SIZES)
def test_chat_stays_in_its_knowledge_base_and_hands_the_rest_over(browser, region, size):  # noqa: F811
    _add(region["services"], "Q3 launch")
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(region["url"])
    page.get_by_role("link", name="Work in all knowledge bases").wait_for()
    assert page.get_by_role("button", name="Show my knowledge bases").count() == 0
    _seen(page, "chat-open", size)
    box = page.get_by_label("Ask a question")
    said = "Archive Q3 launch"
    box.fill(f"@agent {said}")
    box.press("Enter")
    turn = page.locator(f'[data-turn="@agent {said}"]')
    turn.get_by_text("This chat works only in").wait_for()
    assert turn.locator(".fixcard").count() == 0
    _seen(page, "chat-hands-over", size)
    turn.get_by_role("link", name="Do it in the Agent tab").click()
    agent = page.get_by_label("Tell the agent")
    playwright_expect(agent).to_have_value(said)
    playwright_expect(page).to_have_url(f"{region['url']}/agent")
    page.close()


@pytest.mark.parametrize("size", SIZES)
def test_the_agent_works_across_every_knowledge_base(browser, region, size):  # noqa: F811
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    failures: list[str] = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.goto(f"{region['url']}/agent")
    page.get_by_role("heading", name="What should I do?").wait_for()
    _seen(page, "agent-open", size)
    box = page.get_by_label("Tell the agent")

    def say(text: str) -> Any:
        box.fill(text)
        box.press("Enter")
        return page.locator(f'[data-turn="{text}"]').last

    made = say("Create a knowledge base called Q3 launch")
    made.locator(".fixcard").wait_for()
    _seen(page, "agent-create-kb", size)
    made.locator(".fixcard .btn--primary").click()
    made.get_by_text("Q3 launch is ready.").wait_for()
    asks = say("add https://example.com/a")
    asks.get_by_text("Which knowledge base?").wait_for()
    _seen(page, "agent-which", size)
    asks.get_by_role("button", name="Q3 launch").click()
    placed = page.locator('[data-turn="In Q3 launch: add https://example.com/a"]')
    placed.locator(".fixcard").wait_for()
    assert "Q3 launch" in placed.inner_text()
    _seen(page, "agent-placed", size)

    answered = say("What is the architecture?")
    answered.locator(".msg__answer").wait_for()
    answered.get_by_role("region", name="Sources").wait_for()
    _seen(page, "agent-answer", size)
    turns = page.locator("[data-turn]").count()

    gone = say("Archive Q3 launch")
    gone.locator(".fixcard__actions .btn").first.click()
    gone.get_by_text("Q3 launch is archived.").wait_for()

    def lifecycle() -> str:
        asked = "SELECT status FROM knowledge_base_lifecycle WHERE kb_id='q3-launch'"
        return region["services"].state.rows(asked)[0]["status"]

    assert lifecycle() == "archived"
    undo = gone.get_by_role("button", name="Undo")
    assert undo.count() == 1
    undo.click()
    undo.wait_for(state="hidden")
    assert lifecycle() == "active"

    page.reload()
    page.locator('[data-turn="What is the architecture?"] .msg__answer').wait_for()
    assert page.locator("[data-turn]").count() == turns + 1
    page.locator('[data-turn="What is the architecture?"] .agent-sources__page').first.click()
    playwright_expect(page).to_have_url(f"{region['url']}/")
    assert page.locator("[data-turn]").count() == 0, "chat has its own conversation"
    page.goto(f"{region['url']}/agent")
    page.get_by_role("button", name="New conversation").click()
    page.get_by_role("heading", name="What should I do?").wait_for()
    assert not failures
    page.close()


def test_ui_1_ask_follow_stop_approve_and_undo_by_keyboard_on_a_small_phone(
    browser,  # noqa: F811
    region,
    monkeypatch,
):
    size, going = (360, 740), threading.Event()
    answer = assistant.answer

    def slow(*given: Any, **named: Any) -> Any:
        going.wait(20)
        return answer(*given, **named)

    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(f"{region['url']}/agent")
    box = page.get_by_label("Tell the agent")
    box.focus()

    def say(text: str) -> Any:
        box.focus()
        page.keyboard.type(text)
        page.keyboard.press("Enter")
        return page.locator(f'[data-turn="{text}"]').last

    def press(where: Any, name: str) -> None:
        button = where.get_by_role("button", name=name)
        button.wait_for()
        for _ in range(60):
            if button.evaluate("(one) => one === document.activeElement"):
                break
            page.keyboard.press("Tab")
        else:
            raise AssertionError(f"{name} cannot be reached with the Tab key")
        page.keyboard.press("Enter")

    monkeypatch.setattr(assistant, "answer", slow)
    asked = say("What is the architecture?")
    asked.get_by_role("status").wait_for()
    press(page, "Stop")
    asked.get_by_text("Stopped.").wait_for()
    going.set()

    box.evaluate("(one) => one.blur()")
    paused = say("Pause syncing architecture-notes")
    card = paused.locator(".fixcard")
    card.wait_for()
    _seen(page, "agent-360-card", size)
    press(card, card.locator(".btn--primary").inner_text())
    press(paused, "Undo")
    paused.get_by_role("button", name="Undo").wait_for(state="hidden")

    say("Remove the source architecture-notes").locator(".fixcard").wait_for()
    page.goto(f"{region['url']}/agent?view=approvals")
    page.get_by_role("heading", name="Approvals").wait_for()
    _seen(page, "agent-360-approvals", size)
    page.locator("a[href*='approval=']").first.focus()
    page.keyboard.press("Enter")
    page.get_by_text("Nothing happens until you press.").wait_for()
    _seen(page, "agent-360-approval", size)
    press(page, "Decline")
    page.get_by_text("Declined").wait_for()
    page.close()


@pytest.mark.parametrize("size", [(360, 740), (1440, 900)])
def test_ui_3_levels_schedules_approvals_and_spend_are_one_press_away(browser, region, size):  # noqa: F811
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    for link, heading in (
        ("Abilities", "What the agent may do"),
        ("Schedules", "Schedule"),
        ("Approvals", "Approvals"),
        ("Spend and history", "Sessions"),
    ):
        page.goto(f"{region['url']}/agent")
        page.get_by_role("navigation", name="Your agent").get_by_role("link", name=link).click()
        page.get_by_role("heading", name=heading).first.wait_for()
        _seen(page, f"agent-{link.lower().replace(' ', '-')}", size)
    page.goto(f"{region['url']}/agent?view=levels")
    page.get_by_label("Find an action").fill("schedule")
    page.locator(".levels li").first.wait_for()
    assert page.get_by_text("Level 5").count() < 10
    page.close()


@pytest.mark.parametrize("size", [(360, 740), (1440, 900)])
def test_set_4_the_settings_fold_and_show_what_was_changed(browser, region, size):  # noqa: F811
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(f"{region['url']}/agent")
    phone = size[0] <= 860
    corner = page.locator(".agentpage__head").get_by_role("button", name="Answer settings")
    chip = corner if phone else page.locator(".agentpage__settings .settings-chip").first
    chip.wait_for()
    if phone:
        playwright_expect(page.locator(".agentpage__settings .settings-chip")).to_have_count(0)
        playwright_expect(corner).to_be_in_viewport(ratio=1)
        place = corner.bounding_box()
        assert place and min(place["width"], place["height"]) >= 44
        assert place["y"] + place["height"] <= page.locator(".agentpage__links").bounding_box()["y"]
        _seen(page, "agent-settings-corner", size)
        if folder := os.environ.get("PHEASANT_SCREENSHOT_DIR"):
            page.screenshot(path=f"{folder}/agent-corner.png")
    else:
        playwright_expect(corner).to_have_count(0)
    assert not page.locator(".answer-settings--open").count()
    chip.focus()
    page.keyboard.press("Enter")
    panel = page.locator(".answer-settings--open")
    panel.wait_for()
    _seen(page, "agent-settings-panel", size)
    panel.get_by_label("Length").select_option("short")
    panel.get_by_text("Changed for this session").first.wait_for()
    page.keyboard.press("Escape")
    panel.wait_for(state="hidden")
    if phone:
        playwright_expect(chip).to_have_accessible_name("Answer settings, changed")
    else:
        playwright_expect(chip).to_contain_text("changed")
    page.close()


SECRET = "status of the Harrow merger"


@pytest.mark.parametrize("size", SIZES)
def test_a_new_person_in_the_same_tab_never_sees_the_last_ones_words(browser, region, size):  # noqa: F811
    people = {
        "one": "ana@gmail.example",
        "again": "ana@gmail.example",
        "two": "ben@outlook.example",
    }

    def who(route: Any) -> None:
        token = str(route.request.headers.get("authorization") or "").removeprefix("Bearer ")
        if token not in people:
            return route.fulfill(status=401, json={"detail": "Sign in"})
        name = people[token]
        said = {"principal": name, "subject": name, "tenant_id": "t", "person": True}
        more = {"auth_method": "entra_sso", "roles": ["Admin"], "role": "Admin"}
        rights = ["knowledge.use", "sources.manage", "artifacts.manage", "settings.manage"]
        return route.fulfill(json={**said, **more, "permissions": rights})

    with closing(browser.new_page(viewport={"width": size[0], "height": size[1]})) as page:
        page.route("**/auth/me", who)

        def arrive(token: str) -> None:
            page.goto("about:blank")
            page.goto(f"{region['url']}/agent#pheasant_session={token}")
            page.get_by_role("heading", name="Agent", exact=True).wait_for()

        def saved() -> str:
            return page.evaluate("() => JSON.stringify([{...sessionStorage}, {...localStorage}])")

        arrive("one")
        page.get_by_label("Tell the agent").fill(SECRET)
        page.get_by_label("Tell the agent").press("Enter")
        page.get_by_text(SECRET).first.wait_for()
        page.reload()
        page.get_by_text(SECRET).first.wait_for()
        arrive("again")
        page.get_by_text(SECRET).first.wait_for()
        assert SECRET in saved()

        arrive("two")
        assert page.get_by_text(SECRET).count() == 0 and SECRET not in saved()
        page.reload()
        page.get_by_role("heading", name="Agent", exact=True).wait_for()
        assert page.get_by_text(SECRET).count() == 0

        page.get_by_label("Tell the agent").fill(SECRET)
        page.get_by_label("Tell the agent").press("Enter")
        page.get_by_text(SECRET).first.wait_for()
        page.locator(".topbar__account-btn").click()
        page.get_by_role("menuitem", name="API connection").click()
        page.get_by_role("button", name="Sign out", exact=True).click()
        page.wait_for_url(f"{region['url']}/")
        page.get_by_role("navigation").first.wait_for()
        assert SECRET not in saved() and page.get_by_text(SECRET).count() == 0
