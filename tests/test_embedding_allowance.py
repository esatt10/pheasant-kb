from __future__ import annotations

import json
import threading
import time
from typing import Any

import pytest

from pheasant import cancel_scope
from pheasant.search import embedding_client
from pheasant.search.embedding_client import OpenAISpecEmbedder, _AdaptiveRateGate, _Allowance


def test_an_allowance_refills_through_the_minute() -> None:
    held = _Allowance()
    assert held.wait(500, 0.0) == 0.0
    held.observe(600, 0, 0.0)
    assert held.wait(100, 0.0) == pytest.approx(10.0)
    assert held.wait(100, 10.0) == 0.0
    held.spend(100, 10.0)
    assert held.wait(100, 10.0) == pytest.approx(10.0)
    assert held.wait(5_000, 70.0) == 0.0


def test_concurrent_answers_do_not_hand_back_what_was_spent() -> None:
    held = _Allowance()
    held.observe(600, 600, 0.0)
    held.spend(500, 0.0)
    held.observe(600, 550, 0.0)
    assert held.available(0.0) == pytest.approx(100)


def test_indexing_waits_for_the_allowance_and_a_question_does_not() -> None:
    gate = _AdaptiveRateGate()
    gate.configure(4)
    gate.observe({"limit_tokens": 6000.0, "remaining_tokens": 0.0})
    started = time.monotonic()
    gate.acquire(timeout=2)
    assert time.monotonic() - started < 0.1
    gate.acquire(tokens=20)
    assert time.monotonic() - started >= 0.15


def test_a_stopped_sync_does_not_sit_out_the_wait() -> None:
    gate = _AdaptiveRateGate()
    gate.observe({"limit_tokens": 60.0, "remaining_tokens": 0.0})
    signal = cancel_scope.StopSignal()
    threading.Timer(0.1, signal.set).start()
    started = time.monotonic()
    with cancel_scope.bound(signal), pytest.raises(cancel_scope.Stopped):
        gate.acquire(tokens=60)
    assert time.monotonic() - started < 5


def test_the_headers_of_an_answer_set_the_allowance(monkeypatch: pytest.MonkeyPatch) -> None:
    def transport(request: Any, timeout: float) -> bytes:
        embedding_client._ANSWERED.headers = {
            "x-ratelimit-limit-tokens": "1000",
            "x-ratelimit-remaining-tokens": "400",
        }
        return json.dumps({"data": [{"index": 0, "embedding": [1.0]}]}).encode()

    monkeypatch.setattr(embedding_client, "_transport", transport)
    embedder = OpenAISpecEmbedder("https://api.example.com/v1", "m")
    assert embedder.embed(["one"]) == [[1.0]]
    assert embedder._rate_gate._tokens.limit == 1000
    assert embedder._rate_gate._tokens.available(time.monotonic()) <= 420
