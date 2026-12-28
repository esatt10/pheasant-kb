from __future__ import annotations

import multiprocessing
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError

import pytest

from pheasant.assistant import providers
from pheasant.persistence import spend_book
from pheasant.persistence.state_store import StateStore
from pheasant.telemetry import run_scope, spend, spend_hold
from pheasant.telemetry.usage import METER
from tests.test_usage_metering import _config

DOLLAR = 1_000_000
LUNA_CAP = 125_000


@pytest.fixture
def region(tmp_path: Path):
    config = _config(tmp_path)
    state = StateStore()
    state.migrate()
    METER.bind_for(config, state)
    spend.GUARD.bind(config, state)
    yield config, state
    METER.unbind(state)
    spend.GUARD.unbind(state)
    state.close()


def _book(state: Any) -> dict[str, int]:
    rows = state.rows("SELECT spent_micros, reserved_micros FROM spend_buckets")
    return {
        "spent": sum(int(row["spent_micros"]) for row in rows),
        "reserved": sum(int(row["reserved_micros"]) for row in rows),
    }


def _answer(input_tokens: int = 1000, output_tokens: int = 1000) -> dict[str, Any]:
    return {
        "usage": {"prompt_tokens": input_tokens, "completion_tokens": output_tokens},
        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
    }


def _ask(max_output_tokens: int = LUNA_CAP) -> str:
    return providers.complete(
        "openai",
        api_key="k",
        system="s",
        prompt="p",
        model="gpt-6-luna",
        max_output_tokens=max_output_tokens,
    )


def test_calls_at_the_same_moment_do_not_all_pass_the_limit(region, monkeypatch):
    config, state = region
    config.models.monthly_spend_limit = 1.2
    sent: list[int] = []
    gate = threading.Barrier(8, timeout=20)

    def slow(*_args, **_kwargs):
        sent.append(1)
        time.sleep(0.3)
        return _answer(0, 100_000)

    monkeypatch.setattr(providers, "_http_json", slow)

    def one() -> bool:
        gate.wait()
        try:
            _ask()
            return True
        except spend.SpendLimitReached:
            return False

    with ThreadPoolExecutor(8) as pool:
        passed = sum(future.result() for future in [pool.submit(one) for _ in range(8)])
    assert len(sent) == passed == 2, "each call may cost $0.50, so two fit under $1.20"
    assert _book(state) == {"spent": 800_000, "reserved": 0}


def test_the_limit_holds_with_usage_metering_off(region, monkeypatch):
    config, state = region
    METER.unbind(state)
    config.observability.usage = False
    config.models.monthly_spend_limit = 1.0
    monkeypatch.setattr(providers, "_http_json", lambda *a, **k: _answer(0, 100_000))
    _ask()
    _ask()
    with pytest.raises(spend.SpendLimitReached):
        _ask()
    assert _book(state)["spent"] == 800_000
    assert spend.GUARD.over() is None, "$0.20 is left, less than this call could cost"
    config.models.monthly_spend_limit = 0.8
    assert spend.GUARD.over() is not None


def test_a_refused_call_costs_nothing_and_an_unclear_one_costs_its_most(region, monkeypatch):
    _config, state = region
    monkeypatch.setattr(providers, "CONNECTION_RETRY_DELAYS", ())

    def raising(error: BaseException):
        def opened(*_args, **_kwargs):
            raise error

        return opened

    import io

    refused = HTTPError("https://x", 429, "busy", {}, io.BytesIO(b"busy"))
    monkeypatch.setattr(providers.urllib.request, "urlopen", raising(refused))
    with pytest.raises(providers.ProviderError):
        _ask()
    monkeypatch.setattr(providers.urllib.request, "urlopen", raising(URLError("no route")))
    with pytest.raises(providers.ProviderError):
        _ask()
    assert _book(state) == {"spent": 0, "reserved": 0}
    monkeypatch.setattr(providers.urllib.request, "urlopen", raising(TimeoutError()))
    with pytest.raises(providers.ProviderError):
        _ask()
    book = _book(state)
    assert book["reserved"] == 0 and book["spent"] >= 500_000


def test_every_attempt_that_may_have_been_billed_is_counted(region, monkeypatch):
    _config, state = region
    monkeypatch.setattr(providers, "CONNECTION_RETRY_DELAYS", (0.0, 0.0))

    def dropped(*_args, **_kwargs):
        raise ConnectionResetError("dropped")

    monkeypatch.setattr(providers.urllib.request, "urlopen", dropped)
    with pytest.raises(providers.ProviderError):
        _ask()
    rows = state.rows("SELECT state FROM spend_reservations")
    assert [row["state"] for row in rows] == ["lost"] * 3
    assert _book(state)["spent"] >= 1_500_000


def test_a_reply_without_usage_costs_its_most(region, monkeypatch):
    _config, state = region
    reply = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
    monkeypatch.setattr(providers, "_http_json", lambda *a, **k: reply)
    _ask()
    assert _book(state)["spent"] >= 500_000


def test_a_call_inside_an_open_transaction_is_booked_apart_from_it(region, monkeypatch):
    _config, state = region
    monkeypatch.setattr(providers, "_http_json", lambda *a, **k: _answer(0, 100_000))
    with pytest.raises(RuntimeError, match="undone"), state.conn:
        state.conn.execute(
            "INSERT INTO sync_fingerprints(scope, fingerprint, updated_at) VALUES('x','y','z')"
        )
        _ask()
        raise RuntimeError("undone")
    assert state.get_fingerprint("x") is None
    assert _book(state) == {"spent": 400_000, "reserved": 0}


def test_a_crashed_reservation_stays_counted_and_is_written_off_as_spent(region):
    _config, state = region
    bucket = spend_book.Bucket("month:t", "the month", DOLLAR)
    taken = spend_book.take(state, [bucket], 900_000, kind="chat")
    with pytest.raises(spend_book.NoRoom):
        spend_book.take(state, [bucket], 200_000, kind="chat")
    assert spend_book.write_off(state, older_than_seconds=3600) == 0
    assert spend_book.write_off(state, older_than_seconds=-1) == 1
    assert _book(state) == {"spent": 900_000, "reserved": 0}
    with pytest.raises(spend_book.NoRoom):
        spend_book.take(state, [bucket], 200_000, kind="chat")
    assert spend_book.close(state, taken, 100_000), "the late answer corrects the figure once"
    assert not spend_book.close(state, taken, 100_000)
    assert _book(state) == {"spent": 100_000, "reserved": 0}


def test_a_reservation_takes_every_limit_or_none(region):
    _config, state = region
    roomy = spend_book.Bucket("a", "the roomy one", DOLLAR)
    tight = spend_book.Bucket("b", "the tight one", 100_000)
    with pytest.raises(spend_book.NoRoom, match="tight"):
        spend_book.take(state, [roomy, tight], 200_000, kind="chat")
    assert _book(state) == {"spent": 0, "reserved": 0}


def _forty(number: int, start: Any, results: Any, dsn: str) -> None:
    os.environ["PHEASANT_TEST_CHILD"] = str(number)
    from pheasant.persistence.backends import PostgresBackend

    state = StateStore(backend=PostgresBackend(dsn))
    bucket = spend_book.Bucket("run-8", "the limit", 5 * DOLLAR)
    start.wait(60)

    def one(_index: int) -> int:
        try:
            taken = spend_book.take(state, [bucket], 400_000, kind="chat")
        except spend_book.NoRoom:
            return 0
        time.sleep(0.05)
        spend_book.close(state, taken, 300_000)
        return 1

    with ThreadPoolExecutor(20) as pool:
        results.put(sum(pool.map(one, range(20))))
    state.close()


def test_run_8_forty_calls_on_two_processes_never_pass_the_limit(region):
    _config, state = region
    watching = threading.Event()
    most: list[int] = []

    def watch() -> None:
        while not watching.is_set():
            book = _book(state)
            most.append(book["spent"] + book["reserved"])

    context = multiprocessing.get_context("spawn")
    start, results = context.Event(), context.Queue()
    children = [
        context.Process(target=_forty, args=(number, start, results, state.backend.dsn))
        for number in range(2)
    ]
    for child in children:
        child.start()
    watcher = threading.Thread(target=watch)
    watcher.start()
    start.set()
    passed = sum(results.get(timeout=90) for _ in children)
    for child in children:
        child.join(30)
    watching.set()
    watcher.join()
    assert max(most) <= 5 * DOLLAR, "spent and set aside together never pass $5"
    assert 0 < passed < 40
    assert _book(state) == {"spent": passed * 300_000, "reserved": 0}


def _scope(verify: Any = lambda _state: None, limit: int = DOLLAR) -> run_scope.RunScope:
    return run_scope.RunScope("job-1", (spend_book.Bucket("job:1", "this item", limit),), verify)


def test_run_9_background_work_calls_nothing_unpriced_or_unmetered(region, monkeypatch):
    config, state = region
    sent: list[int] = []
    monkeypatch.setattr(providers, "_http_json", lambda *a, **k: sent.append(1) or _answer())
    with run_scope.bind(_scope()), pytest.raises(run_scope.WorkStopped) as stopped:
        providers.complete(
            "openai", api_key="k", system="s", prompt="p", model="gpt-6-sol", max_output_tokens=10
        )
    assert stopped.value.reason == "unpriced"
    config.observability.usage = False
    with run_scope.bind(_scope()), pytest.raises(run_scope.WorkStopped) as stopped:
        _ask()
    assert stopped.value.reason == "unmetered"
    config.observability.usage = True
    spend.GUARD.unbind(state)
    with run_scope.bind(_scope()), pytest.raises(run_scope.WorkStopped):
        _ask()
    assert sent == []


def test_background_work_is_checked_and_booked_to_its_item_before_each_call(region, monkeypatch):
    _config, state = region
    monkeypatch.setattr(providers, "_http_json", lambda *a, **k: _answer(0, 100_000))
    scope = _scope()
    with run_scope.bind(scope):
        _ask()
        _ask()
        with pytest.raises(run_scope.WorkStopped, match="this item"):
            _ask()
        with pytest.raises(run_scope.WorkStopped):
            _ask(1)
    assert scope.stopped is not None and scope.stopped.reason == "budget"
    booked = spend_book.used(state, ["job:1"])["job:1"]
    assert booked == {"spent": 800_000, "reserved": 0}

    def paused(_state: Any) -> None:
        raise run_scope.WorkStopped("paused", "paused")

    with run_scope.bind(_scope(paused)), pytest.raises(run_scope.WorkStopped, match="paused"):
        _ask(1)
    assert spend_book.used(state, ["job:1"])["job:1"] == booked


def test_an_unpriced_model_still_answers_a_person(region, monkeypatch):
    _config, state = region
    monkeypatch.setattr(providers, "_http_json", lambda *a, **k: _answer())
    assert (
        providers.complete(
            "openai", api_key="k", system="s", prompt="p", model="gpt-6-sol", max_output_tokens=10
        )
        == "ok"
    )
    assert _book(state) == {"spent": 0, "reserved": 0}


def test_embedding_and_rerank_calls_are_held_too(region, monkeypatch):
    from pheasant.search import embedding_client

    _config, state = region
    seen: list[Any] = []

    def transport(*_args, **_kwargs):
        seen.append(spend_hold.current())
        return b'{"data":[{"index":0,"embedding":[0.1]}],"usage":{"prompt_tokens":5}}'

    monkeypatch.setattr(embedding_client, "_transport", transport)
    monkeypatch.setenv("TEST_EMBED_KEY", "k")
    embedder = embedding_client.OpenAISpecEmbedder(
        base_url="https://example.invalid/v1",
        model="text-embedding-3-small",
        api_key_env="TEST_EMBED_KEY",
    )
    embedder.embed(["hello"])
    assert seen and seen[0] is not None and seen[0].paid_micros is not None
