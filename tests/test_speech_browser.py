from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from pheasant.api.app import create_app
from pheasant.config.assistant_speech import AssistantSpeechSettings
from pheasant.config.outbound import OutboundSettings
from pheasant.services import assistant, speech
from tests.drafting import seed
from tests.fake_realtime import serve, stop
from tests.fake_speech import FRAME, KEY, FakeSpeech
from tests.test_findings_browser import SIZES, _fits
from tests.test_receipt_browser import DIST, browser  # noqa: F811,F401

SAID = (
    "The filewatch daemon restarts nightly at 03:00 UTC [1]. Ask the platform team first.\n\n"
    "```python\nprint('restart')\n```\n"
)


@pytest.fixture()
def region(loaded_config: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    fake = FakeSpeech(audio=FRAME * 90)
    voice_server, voice_thread, voice_url = serve(fake.app())
    speech._VOICES.clear()
    loaded_config.assistant.speech = AssistantSpeechSettings(base_url=voice_url)
    loaded_config.sync.scheduler.enabled = False

    real = assistant.answer

    def answer(context: Any, request: Any, **more: Any) -> dict[str, Any]:
        cited = {
            "index": 1,
            "used": True,
            "node_id": "chunk:restarts",
            "snippet": "The filewatch daemon restarts nightly at 03:00 UTC.",
            "score": 1.0,
            "source_id": "architecture-notes",
            "relative_path": "restarts.md",
            "title": "Restarts",
        }
        found = real(context, request, **more)
        return {**found, "answer": SAID, "mode": "llm", "citations": [cited], "visual": None}

    monkeypatch.setattr(assistant, "answer", answer)
    seed(loaded_config)
    server, serving, url = serve(create_app(loaded_config))
    try:
        yield {"url": url, "fake": fake, "config": loaded_config}
    finally:
        stop(server, serving)
        stop(voice_server, voice_thread)


def _ask(browser: Any, region: dict[str, Any], size: tuple[int, int]) -> Any:  # noqa: F811
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.on("pageerror", lambda error: print("page error", error))
    page.goto(f"{region['url']}/")
    _question(page)
    return page


def _question(page: Any) -> None:
    before = page.locator(".msg__answer").count()
    box = page.locator(".composer textarea")
    box.fill("When does the filewatch daemon restart?")
    box.press("Enter")
    page.locator(".msg__answer").nth(before).wait_for()


@pytest.mark.parametrize("size", SIZES)
def test_an_answer_is_read_and_marked_by_mouse_and_keyboard(browser, region, size):  # noqa: F811
    page = _ask(browser, region, size)
    assert region["fake"].said == []
    page.get_by_role("button", name="Listen", exact=True).click()
    bar = page.get_by_role("group", name="Listen")
    bar.get_by_text("Now reading from restarts.md").wait_for()
    assert "This voice is AI-generated." in bar.inner_text()
    marked = page.evaluate("() => [...CSS.highlights.get('pheasant-speech')].map(String).join('')")
    assert marked.startswith("The filewatch daemon restarts nightly at 03:00 UTC")
    assert page.locator(".cite-chip--spoken").count() == 1
    _fits(page, "listen", size)
    bar.get_by_label("Speed").select_option("1.25")
    bar.get_by_role("button", name="Pause").focus()
    page.keyboard.press("Enter")
    bar.get_by_role("button", name="Play").wait_for()
    bar.get_by_role("button", name="Next sentence").press("Enter")
    page.wait_for_function(
        "() => [...(CSS.highlights.get('pheasant-speech') ?? [])].map(String).join('')"
        ".startsWith('Ask the platform team')"
    )
    bar.get_by_text("There is a code example here.").wait_for()
    page.get_by_role("button", name="Listen", exact=True).wait_for(timeout=15_000)
    assert [text for _voice, text in region["fake"].said] == [
        "The filewatch daemon restarts nightly at 03:00 UTC.",
        "Ask the platform team first.",
        "There is a code example here.",
    ]
    page.close()


def test_new_answers_are_read_only_after_someone_asks_for_it(browser, region):  # noqa: F811
    page = _ask(browser, region, SIZES[1])
    page.get_by_role("button", name="Listen", exact=True).click()
    page.get_by_label("Read new answers to me").check()
    page.get_by_role("button", name="Stop listening").click()
    _question(page)
    page.get_by_role("group", name="Listen").wait_for()
    assert page.get_by_role("group", name="Listen").count() == 1
    page.close()


def test_listen_says_why_it_is_off_in_a_closed_install(browser, region):  # noqa: F811
    region["config"].assistant.speech = AssistantSpeechSettings()
    region["config"].security.outbound = OutboundSettings(mode="listed", allow=[])
    page = _ask(browser, region, SIZES[0])
    page.get_by_role("button", name="Listen", exact=True).click()
    page.get_by_text("api.elevenlabs.io is not one of them").wait_for()
    _fits(page, "listen-off", SIZES[0])
    assert region["fake"].said == []
    page.close()


def test_without_a_key_there_is_no_button(browser, region, monkeypatch):  # noqa: F811
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    page = _ask(browser, region, SIZES[1])
    page.get_by_role("group", name="This answer").wait_for()
    page.wait_for_timeout(500)
    assert page.get_by_role("button", name="Listen", exact=True).count() == 0
    page.close()
