from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

from pheasant import extensions, stage_clock
from pheasant.assistant import after_answer, providers, shown_passages
from pheasant.evaluation import latency
from pheasant.services import answer_late, step_runner
from pheasant.telemetry import stage_ledger
from pheasant.terminal import show


def test_every_second_is_named_or_counted_as_unnamed() -> None:
    with stage_clock.clocked() as clock:
        with stage_clock.stage("find"):
            time.sleep(0.02)
            with stage_clock.stage("search:text"):
                stage_clock.model_called("embedder")
                stage_clock.model_used(100, 5, 40, True)
        time.sleep(0.02)
        stage_clock.mark(stage_clock.FIRST_PASSAGES)
        stage_clock.mark(stage_clock.FIRST_PASSAGES)
    told = clock.report()
    assert [one["stage"] for one in told["stages"]] == ["find", "search:text"]
    inner = told["stages"][1]
    assert inner["within"] == "find" and inner["model"] == "embedder"
    assert (inner["cached_input_tokens"], inner["uncached_input_tokens"]) == (40, 60)
    assert told["unnamed_ms"] >= 15
    assert told["named_ms"] + told["unnamed_ms"] == pytest.approx(told["total_ms"], abs=0.3)
    assert told["first_passages_ms"] >= 35


def test_cached_tokens_reported_apart_are_added_to_the_input() -> None:
    with stage_clock.clocked() as clock, stage_clock.stage("write"):
        stage_clock.model_used(60, 5, 40, False)
    one = clock.report()["stages"][0]
    assert not one.get("model_calls") and "input_tokens" not in one
    with stage_clock.clocked() as clock, stage_clock.stage("write"):
        stage_clock.model_called("claude")
        stage_clock.model_used(60, 5, 40, False)
    one = clock.report()["stages"][0]
    assert (one["input_tokens"], one["uncached_input_tokens"]) == (100, 60)


def test_without_a_clock_nothing_is_kept() -> None:
    with stage_clock.stage("find") as span:
        assert span is None
    assert stage_clock.current() is None


def test_quantiles_stay_within_a_bucket() -> None:
    counts: dict[int, int] = {}
    for milliseconds in range(1, 1001):
        bucket = stage_ledger.bucket_of(milliseconds)
        counts[bucket] = counts.get(bucket, 0) + 1
    assert stage_ledger.quantile(counts, 0.5) == pytest.approx(500, rel=0.2)
    assert stage_ledger.quantile(counts, 0.95) == pytest.approx(950, rel=0.2)
    assert stage_ledger.quantile({}, 0.5) is None


def test_passages_are_shown_short_and_capped() -> None:
    one = SimpleNamespace(
        title="a", source_id="s", relative_path="a.md", node_id="n", chunk_id="c",
        heading_path=None, snippet="word " * 200,
    )  # fmt: skip
    told = shown_passages.shown([one] * 12)
    assert told["found"] == 12 and len(told["passages"]) == 8
    assert len(told["passages"][0]["preview"]) <= 241


def test_a_shown_passage_reads_as_words_and_keeps_its_code_names() -> None:
    text = "### Decide ![The panel](a/b.png) **Nothing** is [kept](x.md) by `verify_node` # 4"
    assert shown_passages._preview(text) == "Decide Nothing is kept by verify_node # 4"


def test_checks_wait_only_for_a_caller_that_can_read_them_later() -> None:
    assert after_answer.waiting() is None
    with after_answer.bound(after_answer.After(late=False)):
        assert after_answer.waiting() is None and after_answer.current() is not None
    with after_answer.bound(after_answer.After()) as after:
        assert after_answer.waiting() is after


def test_what_a_late_check_found_joins_the_answer() -> None:
    answer = {"answer": "Five days [1].", "steps": [{"name": "answer"}], "conflicts": {"pairs": []}}
    told = {
        "status": "done",
        "conflicts": {"pairs": [{"id": "x"}]},
        "steps": [{"name": "conflicts"}],
        "note": "Two sources disagree.",
    }
    whole = answer_late.merged(answer, told)
    assert whole["conflicts"]["pairs"] == [{"id": "x"}]
    assert [one["name"] for one in whole["steps"]] == ["answer", "conflicts"]
    assert whole["answer"].endswith("Two sources disagree.")
    assert answer["answer"] == "Five days [1]."


def _slow(name: str, seconds: float) -> Any:
    def hook(_given: Any, hits: list[dict[str, Any]]) -> None:
        hits[0]["seen"] = name
        time.sleep(seconds)
        hits[0]["finished"] = name

    return extensions.Extension(
        id=name, api_version=extensions.API_VERSION, passage_labels=hook, budget_seconds=0.15
    )


def test_a_slow_extension_is_cut_off_and_changes_nothing(monkeypatch) -> None:
    hits = [{"title": "a"}]
    monkeypatch.setattr(extensions, "installed_extensions", lambda: [_slow("tortoise", 1.0)])
    began = time.perf_counter()
    with stage_clock.clocked() as clock:
        extensions.label_passages(object(), hits)
    assert time.perf_counter() - began < 0.6
    assert hits == [{"title": "a"}], "a half-finished hook leaves no mark"
    one = clock.report()["stages"][0]
    assert one["stage"] == "ext:tortoise" and one["outcome"] == stage_clock.CUT_OFF
    monkeypatch.setattr(extensions, "installed_extensions", lambda: [_slow("hare", 0.0)])
    extensions.label_passages(object(), hits)
    assert hits[0]["finished"] == "hare"


def _row(n: int, do: str) -> dict[str, Any]:
    return {"n": n, "said": {"do": do}}


def test_only_the_reads_before_a_change_run_side_by_side(monkeypatch) -> None:
    reads = sorted(step_runner.words.READS)
    writes = "pause_source"
    assert writes not in step_runner.words.READS
    rows = [_row(1, reads[0]), _row(2, reads[1]), _row(3, writes), _row(4, reads[0])]
    assert [one["n"] for one in step_runner._leading_reads(rows)] == [1, 2]
    assert step_runner._leading_reads(rows[2:]) == []
    ran: list[int] = []

    def read(_context: Any, _held: Any, _claim: str, one: dict[str, Any], _scope: Any) -> None:
        time.sleep(0.3)
        ran.append(one["n"])

    monkeypatch.setattr(step_runner, "_read_step", read)
    five = [_row(n, reads[0]) for n in range(1, 6)]
    began = time.perf_counter()
    step_runner._side_by_side(None, {"id": "x"}, "c", five, None)
    assert time.perf_counter() - began < 0.6 and sorted(ran) == [1, 2, 3, 4, 5]


@pytest.mark.parametrize(
    ("url", "keyed"),
    [
        ("https://api.openai.com/v1", True),
        ("https://one.services.ai.azure.com/openai/v1", True),
        ("https://one.example.com/v1", False),
    ],
)
def test_a_cache_key_goes_only_where_it_is_known(url: str, keyed: bool) -> None:
    assert providers._caches_by_key(url) is keyed


def test_the_command_line_says_where_the_time_went() -> None:
    with stage_clock.clocked() as clock, stage_clock.stage("write"):
        stage_clock.model_called("gpt")
    said = show.timings({"timings": clock.report()})
    assert "write:" in said and "gpt" in said and "not named" in said
    assert "did not say" in show.timings({})


def test_the_latency_bench_reads_stages_and_facts() -> None:
    timings = {"unnamed_ms": 5.0, "stages": [{"stage": "write", "ms": 40.0}]}
    runs = [
        {"id": "a", "seconds": s, "passages_seconds": 0.1, "timings": timings,
         "facts": latency.facts("It uses Effort", [["effort", "work"], "missing"])}
        for s in (1.0, 2.0, 3.0)
    ]  # fmt: skip
    result = {"kind": "answer", "cases": 1, "repeats": 3, "runs": runs, "failed": []}
    rows = {one["what"]: one for one in latency.summary(result)}
    assert rows["whole, as the caller waited"]["p50_ms"] == 2000
    assert rows["stage write"]["p95_ms"] == 40
    assert "Facts kept: 3 of 6." in latency.markdown(result)
