from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.assistant_speech import AssistantSpeechSettings
from pheasant.config.outbound import OutboundSettings
from pheasant.security import destinations
from pheasant.services import speech
from pheasant.speech.script import parts
from tests.fake_realtime import serve, stop
from tests.fake_speech import KEY, FakeSpeech, settle

TEXT = "Refunds take 30 days [1]. Ask Kim first [2]."


class Region:
    def __init__(self, config: Any, fake: FakeSpeech) -> None:
        self.fake = fake
        self.config = config
        self.app = create_app(config)
        self.client = TestClient(self.app)
        self.context = self.app.state.services

    def play(self, status: int = 200, **body: Any) -> bytes:
        sent = self.client.post("/speech", json=body)
        assert sent.status_code == status, sent.text
        return sent.content


@pytest.fixture()
def fake() -> Iterator[FakeSpeech]:
    found = FakeSpeech()
    server, serving, url = serve(found.app())
    found.url = url
    try:
        yield found
    finally:
        stop(server, serving)


@pytest.fixture()
def region(loaded_config: Any, fake: Any, monkeypatch: pytest.MonkeyPatch) -> Region:
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    speech._VOICES.clear()
    loaded_config.assistant.speech = AssistantSpeechSettings(base_url=fake.url)
    return Region(loaded_config, fake)


def test_code_wide_tables_and_source_numbers_are_not_read_out():
    said = parts(
        "## Refunds\n\nThey take **30 days** [1, 2]. See https://www.example.com/a/b?c=1.\n\n"
        "```python\nprint(1)\n```\n\n| a | b | c | d |\n|---|---|---|---|\n| 1 | 2 | 3 | 4 |\n\n"
        "| Plan | Price |\n|---|---|\n| Team | $20 [3] |\n\nSo $E = mc^2$ holds.\n"
    )
    assert [part.spoken for part in said] == [
        "Refunds",
        "They take 30 days.",
        "See example.com",
        "There is a code example here.",
        "There is a table here with 4 columns and 1 row.",
        "Plan: Team; Price: $20.",
        "So a formula holds.",
    ]
    assert [part.cites for part in said if part.cites] == [(1, 2), (3,)]


def test_a_text_is_read_and_paid_for_once(region):
    shown = region.client.post("/speech/script", json={"text": TEXT}).json()
    assert [(p["text"], p["cites"]) for p in shown["parts"]] == [
        ("Refunds take 30 days.", [1]),
        ("Ask Kim first.", [2]),
    ]
    assert shown["note"] == "This voice is AI-generated." and region.fake.said == []
    whole = region.play(text=TEXT)
    assert whole == region.fake.audio * 2
    assert region.fake.said == [
        ("warm-1", "Refunds take 30 days."),
        ("warm-1", "Ask Kim first."),
    ]
    assert "model_id=eleven_v4_turbo" in region.fake.queries[0]
    started = time.monotonic()
    assert region.play(text=TEXT, part=1) == region.fake.audio
    print(f"replayed in {(time.monotonic() - started) * 1000:.0f} ms")
    assert len(region.fake.said) == 2
    assert region.client.post("/speech/script", json={"text": TEXT}).json()["new_characters"] == 0


def test_two_clicks_at_once_pay_once(region):
    region.fake.wait = 0.5
    heard: list[bytes] = []
    clicks = [
        threading.Thread(target=lambda: heard.append(region.play(text="Twice at once.")))
        for _ in range(4)
    ]
    for click in clicks:
        click.start()
    for click in clicks:
        click.join()
    assert heard == [region.fake.audio] * 4 and len(region.fake.said) == 1
    rows = region.context.state.rows(
        "SELECT spent_micros, reserved_micros FROM spend_buckets WHERE bucket LIKE 'speech-day:%'"
    )
    assert [tuple(dict(row).values()) for row in rows] == [(len("Twice at once."), 0)]


def test_what_is_spoken_counts_toward_the_monthly_limit(region):

    region.play(text="x" * 25 + ".")
    [row] = region.context.state.rows(
        "SELECT actual_micros, state FROM spend_reservations WHERE kind='speech'"
    )
    assert (row["actual_micros"], row["state"]) == (26 * 40, "settled")


def test_the_daily_minutes_stop_new_speech_and_not_a_replay(region):
    region.config.agents = replace(region.config.agents, speech_minutes_per_day=0.03)
    region.play(text="Short enough to say.")
    refused = region.client.post("/speech", json={"text": "This one is over the limit."})
    assert (refused.status_code, refused.json()["code"]) == (429, "SPEECH_DAILY_LIMIT")
    assert region.play(text="Short enough to say.")
    assert len(region.fake.said) == 1
    assert region.client.get("/speech").json()["minutes_left"] == 0


def test_a_failure_is_said_and_can_be_tried_again(region):
    region.fake.drop_after = 0
    failed = region.client.post("/speech", json={"text": "It drops."})
    assert (failed.status_code, failed.json()["retryable"]) == (503, True)
    assert KEY not in failed.text
    region.fake.drop_after = None
    assert region.play(text="It drops.") == region.fake.audio


def test_a_listener_who_leaves_does_not_waste_what_was_paid(region):
    sound = speech.audio(region.context, speech.Ask(text="Leave early."))
    next(sound)
    sound.close()
    settle(lambda: region.context.state.rows("SELECT id FROM speech_clips WHERE state='ready'"))
    assert region.play(text="Leave early.") == region.fake.audio
    assert len(region.fake.said) == 1


def test_without_a_key_listen_is_off_and_says_why(loaded_config, monkeypatch):
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    client = TestClient(create_app(loaded_config))
    found = client.get("/speech").json()
    assert (found["available"], found["blocked"]) == (False, False)
    assert client.post("/speech", json={"text": "Hello."}).status_code == 503
    assert not [d for d in destinations.inventory(loaded_config) if d.capability == "speech"]


def test_a_listed_install_sends_no_text_to_an_unlisted_speech_service(region, monkeypatch):
    from pheasant.deployment import roles

    region.config.assistant.speech = AssistantSpeechSettings()
    region.config.security.outbound = OutboundSettings(mode="listed", allow=[])
    found = region.client.get("/speech").json()
    assert (found["available"], found["blocked"]) == (False, True)
    assert "api.elevenlabs.io" in found["reason"]

    def never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("text left the install")

    monkeypatch.setattr("pheasant.speech.adapters.ElevenLabs.stream", never)
    refused = region.client.post("/speech", json={"text": "Private words."})
    assert (refused.status_code, refused.json()["code"]) == (503, "SPEECH_NOT_CONFIGURED")
    [listed] = [
        d for d in destinations.report(region.config)["destinations"] if d["capability"] == "speech"
    ]
    assert (listed["host"], listed["allowed"]) == ("api.elevenlabs.io", False)
    region.config.assistant.enabled = True
    monkeypatch.setattr(
        destinations,
        "inventory",
        lambda c: [destinations.Destination("speech", "api.elevenlabs.io", "x")],
    )
    monkeypatch.setattr(destinations, "enforce", lambda _c: True)
    roles._validate_destinations(region.config)


def test_a_speech_server_of_your_own_needs_no_key(region, fake, monkeypatch):
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    region.config.assistant.speech = AssistantSpeechSettings(
        provider="openai_compatible", base_url=f"{fake.url}/v1", voice="af_heart"
    )
    assert region.play(text="From inside.") == fake.audio
    assert fake.said == [("af_heart", "From inside.")]


def test_a_link_plays_once_and_never_holds_the_key(region):
    made = region.client.post("/speech/links", json={"text": TEXT}).json()
    assert KEY not in str(made) and made["plays"] == 1
    path = made["url"][made["url"].index("/speech/links/") :]
    assert region.client.get(path).content == region.fake.audio * 2
    again = region.client.get(path)
    assert (again.status_code, again.json()["code"]) == (404, "SPEECH_LINK_USED")
    late = region.client.post("/speech/links", json={"text": TEXT}).json()["url"]
    region.context.state.execute(
        "UPDATE auth_tokens SET expires_at='2020-01-01T00:00:00+00:00' WHERE kind='speech_link'"
    )
    assert region.client.get(late[late.index("/speech/links/") :]).status_code == 404


def test_an_item_someone_cannot_open_is_not_read(region):
    for kind in ("artifact", "prepared", "scheduled"):
        refused = region.client.post("/speech", json={"kind": kind, "id": "not-mine/x"})
        assert refused.status_code == 404, (kind, refused.text)
    assert region.fake.said == []


def test_a_saved_answer_is_read(region):
    saved = region.client.post("/artifacts", json={"title": "Refunds", "markdown": TEXT})
    assert saved.status_code == 200, saved.text
    found = region.client.post(
        "/speech/script", json={"kind": "artifact", "id": saved.json()["id"]}
    ).json()
    assert [part["text"] for part in found["parts"]][-1] == "Ask Kim first."


def test_speech_is_in_the_usage_totals(loaded_config, fake, monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    speech._VOICES.clear()
    loaded_config.assistant.speech = AssistantSpeechSettings(base_url=fake.url)
    loaded_config.observability.usage = True
    region = Region(loaded_config, fake)
    region.play(text="x" * 24 + ".")
    totals = region.client.get("/usage").json()["totals"]
    assert totals["speech_cost"] == pytest.approx(0.001) and totals["cost"] >= 0.001


def _prepared(region: Region, person: str) -> str:
    from pheasant.persistence import prepared as store

    made = store.add(
        region.context.state,
        {
            "kb_id": region.config.knowledge_base_id,
            "person": person,
            "kind": "note",
            "subject": f"s-{person}",
            "subject_version": "1",
            "place": "ready",
            "title": "Refund wording",
            "summary": "The page now says 60 days.",
            "why": "you wrote it",
            "request": {"edits": [{"sentence": "a", "before": "30 days.", "text": "60 days."}]},
            "sources": [],
        },
    )
    assert made
    return made


def test_a_prepared_item_is_read_only_to_its_person(region):
    mine = _prepared(region, "anonymous")
    read = region.client.post("/speech/script", json={"kind": "prepared", "id": mine})
    assert [part["text"] for part in read.json()["parts"]] == [
        "Refund wording.",
        "The page now says 60 days.",
        "Now: 30 days.",
        "New: 60 days.",
        "Why you: you wrote it",
    ]
    theirs = _prepared(region, "someone-else")
    for path in ("/speech", "/speech/script", "/speech/links"):
        refused = region.client.post(path, json={"kind": "prepared", "id": theirs})
        assert refused.status_code == 404, path
    assert region.fake.said == []


def test_a_scheduled_result_is_read(region, monkeypatch):
    from pheasant.services import schedules

    held = {
        "schedule": {"task": "Refund changes"},
        "results": [{"id": "r1", "answer": "Nothing moved [1]."}],
    }
    monkeypatch.setattr(schedules, "results", lambda *_a, **_k: held)
    read = region.client.post("/speech/script", json={"kind": "scheduled", "id": "t1/r1"}).json()
    assert (read["title"], read["parts"][0]["text"]) == ("Refund changes", "Nothing moved.")
    gone = region.client.post("/speech/script", json={"kind": "scheduled", "id": "t1/r2"})
    assert gone.status_code == 404


def test_the_tools_give_a_link_and_the_voices(region):
    import asyncio
    import json

    from pheasant.mcp_server.server import create_mcp_server

    server = create_mcp_server(region.config)

    def call(name: str, **arguments: Any) -> dict[str, Any]:
        found = asyncio.run(server.call_tool(name, arguments))
        return json.loads(found.content[0].text)

    assert [voice["name"] for voice in call("list_voices")["voices"]] == ["Warm", "Clear"]
    made = call("read_aloud", text=TEXT, voice="clear-2")
    assert KEY not in str(made) and made["voice"] == "clear-2" and region.fake.said == []
    path = made["url"][made["url"].index("/speech/links/") :]
    assert region.client.get(path).content == region.fake.audio * 2


def test_every_sentence_of_a_link_is_spoken_as_the_person_who_asked(region, monkeypatch):
    from pheasant.services import kb_scope

    seen = []
    real = speech._bought

    def bought(context: Any, line: Any, text: str, chunks: Any) -> Any:
        seen.append((line.person, kb_scope.current()))
        return real(context, line, text, chunks)

    monkeypatch.setattr(speech, "_bought", bought)
    made = region.client.post("/speech/links", json={"text": TEXT}).json()["url"]
    region.client.get(made[made.index("/speech/links/") :])
    assert seen == [("anonymous", region.config.knowledge_base_id)] * 2


def test_a_link_to_an_item_the_person_can_no_longer_open_plays_nothing(region):
    mine = _prepared(region, "anonymous")
    made = region.client.post("/speech/links", json={"kind": "prepared", "id": mine})
    url = made.json()["url"]
    region.context.state.execute("UPDATE prepared_items SET person='someone-else'")
    assert region.client.get(url[url.index("/speech/links/") :]).status_code == 404
    assert region.fake.said == []


def test_a_draft_is_read_without_its_marks(region, monkeypatch):
    from pheasant.services import artifacts

    unit = {"text": "Refunds take 30 days.", "citations": [1], "origin": "source"}
    added = {"text": "Plan ahead.", "citations": [], "origin": "added"}
    draft = {
        "sections": [
            {"title": "Refunds", "blocks": [{"type": "paragraph", "sentences": [unit, added]}]}
        ]
    }
    monkeypatch.setattr(
        artifacts, "get", lambda *_a, **_k: {"title": "Guide", "payload": {"draft": draft}}
    )
    read = region.client.post("/speech/script", json={"kind": "artifact", "id": "d1"}).json()
    assert [(part["text"], part["cites"]) for part in read["parts"]] == [
        ("Refunds", []),
        ("Refunds take 30 days.", [1]),
        ("Plan ahead.", []),
    ]
