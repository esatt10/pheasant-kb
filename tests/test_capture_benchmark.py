from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pheasant_capture")

import httpx  # noqa: E402
from pheasant_capture import benchmark, replay  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC = benchmark.load_spec(REPO_ROOT / "benchmarks" / "capture-benchmark.json")
REGION_SUITES = {"o1", "search_scale", "trail_scale", "agent", "sign_in_sites", "load"}
LOCAL_SUITES = {"gates"}


class FakeRegion:
    def __init__(self) -> None:
        self.captures: dict[str, str] = {}
        self.targets: list[str] = []
        self.name = "bench-collection"
        self.rescued: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        body = json.loads(request.content) if request.content else None
        if method == "POST" and path == "/captures":
            capture_id = f"c{len(self.captures)}"
            self.captures[capture_id] = json.dumps(body)
            return _json({"capture_id": capture_id, "knowledge_base": "region"})
        if method == "DELETE" and path.startswith("/captures/"):
            self.captures.pop(path.rsplit("/", 1)[1], None)
            return _json({"deleted": True})
        if method == "POST" and path == "/search":
            words = body["query"].lower().split()
            hits = [
                {"url": json.loads(text).get("url"), "text": text}
                for text in self.captures.values()
                if any(word in text.lower() for word in words)
            ]
            return _json({"hits": hits[: body.get("max_results", 10)]})
        if method == "POST" and path == "/trail/events":
            return _json({"accepted": len(body["events"])})
        if method == "PUT" and path == "/trail/settings":
            return _json({"collectors": body["collectors"]})
        if method == "POST" and path == "/trail/agent-events":
            return _json({"recorded": len(body["events"])})
        if method == "GET" and path == "/agent-searches":
            return _json({"searches": [], "count": 0})
        if method == "POST" and path == "/sources/quick-add":
            self.targets.append(body["target"])
            return _json({"name": self.name})
        if method == "GET" and path == "/me/browser-jobs":
            return _json({"jobs": [{"job_id": "bj-1", "source": self.name}]})
        if method == "GET" and path == "/browser-jobs/bj-1":
            urls = [
                {"url": t, "reason": "http_401" if "/signin/" in t else "script_shell"}
                for t in self.targets
            ]
            return _json({"job_id": "bj-1", "urls": urls})
        if method == "POST" and path == "/browser-jobs/bj-1/token":
            return _json({"token": "t", "urls": self.targets})
        if method == "POST" and path == "/browser-jobs/bj-1/items":
            self.rescued |= {item["url"] for item in body["items"]}
            return _json({"pages_read": len(self.rescued)})
        if method == "GET" and path.endswith("/wait"):
            unread = [
                {
                    "path": target,
                    "url": target,
                    "reason": "sign_in_page" if "/signin/" in target else "script_shell",
                }
                for target in self.targets
                if target not in self.rescued
            ]
            readable = len(self.targets) - len(unread)
            percent = 100.0 * readable / len(self.targets) if self.targets else 100.0
            return _json(
                {
                    "status": "finished",
                    "health": {"percent": percent},
                    "last_sync": {"unreadable": unread},
                }
            )
        return httpx.Response(404, json={"detail": f"no fake route for {method} {path}"})


def _json(value: Any) -> httpx.Response:
    return httpx.Response(200, json=value)


def _run(tmp_path: Path, fake: FakeRegion | None = None, *, region: bool = True, **extra: Any):
    fake = fake or FakeRegion()
    transport = httpx.MockTransport(fake)
    client = httpx.Client(base_url="https://region.test", transport=transport)
    scale_name = "tiny"
    return benchmark.Run(
        spec=SPEC,
        scale_name=scale_name,
        scale=SPEC["scales"][scale_name],
        region_url="https://region.test" if region else None,
        region=benchmark.Region(client) if region else None,
        token="token" if region else None,
        people_tokens=extra.pop("people_tokens", []),
        site_host=None,
        baseline={},
        replay_labels=extra.pop("replay_labels", None),
        replay_outcomes=extra.pop("replay_outcomes", None),
        transport=transport,
        **extra,
    )


def test_every_suite_has_an_implementation_and_targets_name_declared_fields() -> None:
    assert set(benchmark.IMPLEMENTATIONS) == set(SPEC["suites"])
    for name, suite in SPEC["suites"].items():
        assert len(set(suite["fields"])) == len(suite["fields"]), name
        assert set(suite["targets"]) <= set(suite["fields"]), name
        for rule in suite["targets"].values():
            assert rule["op"] in benchmark.OPS and rule["objective"], name


@pytest.mark.parametrize("name", sorted(REGION_SUITES | LOCAL_SUITES))
def test_each_runner_emits_its_declared_fields_on_a_tiny_corpus(tmp_path: Path, name: str) -> None:
    run = _run(tmp_path, people_tokens=["personal-key-1", "personal-key-2"])
    result = benchmark.run_suite(name, SPEC, run)
    assert result["status"] == "ok", result
    assert set(result["fields"]) == set(SPEC["suites"][name]["fields"])
    assert set(result["targets"]) == set(SPEC["suites"][name]["targets"])


def test_numeric_measurements_are_numbers_on_a_tiny_corpus(tmp_path: Path) -> None:
    result = benchmark.run_suite("o1", SPEC, _run(tmp_path))
    assert result["status"] == "ok", result
    assert result["fields"]["pages"] == 3
    assert isinstance(result["fields"]["click_to_receipt_p95_ms"], float)
    assert result["fields"]["searchable_timeouts"] == 0
    assert result["targets"]["click_to_receipt_p95_ms"]["met"] is True


def test_region_suites_are_not_run_without_a_region(tmp_path: Path) -> None:
    run = _run(tmp_path, region=False)
    for name in sorted(REGION_SUITES):
        result = benchmark.run_suite(name, SPEC, run)
        assert result["status"] == "not_run", name
        assert "region" in result["reason"] or "personal" in result["reason"], name


def test_load_needs_one_personal_key_per_person(tmp_path: Path) -> None:
    result = benchmark.run_suite("load", SPEC, _run(tmp_path))
    assert result["status"] == "not_run"
    assert "personal key" in result["reason"]


def test_browser_is_not_run_when_the_extension_is_not_built(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(benchmark, "BROWSER_BUILD", tmp_path / "missing")
    result = benchmark.run_suite("browser", SPEC, _run(tmp_path, region=False))
    assert result["status"] == "not_run"


def test_replay_scores_labelled_files(tmp_path: Path) -> None:
    labels = tmp_path / "labels.jsonl"
    outcomes = tmp_path / "outcomes.jsonl"
    labels.write_text(
        "\n".join(
            json.dumps(record)
            for record in (
                {"id": "u1", "kind": "upload", "work": True},
                {"id": "u2", "kind": "upload", "work": False},
                {"id": "u3", "kind": "upload", "work": True},
                {"id": "a1", "kind": "hand_added"},
                {"id": "a2", "kind": "hand_added"},
                {"id": "u4", "kind": "upload", "work": True},
            )
        ),
        encoding="utf-8",
    )
    outcomes.write_text(
        "\n".join(
            json.dumps(record)
            for record in (
                {
                    "id": "u1",
                    "in_place_day7": True,
                    "removed_by_user": False,
                    "removed_reason": None,
                },
                {
                    "id": "u2",
                    "in_place_day7": False,
                    "removed_by_user": True,
                    "removed_reason": "not_work",
                },
                {
                    "id": "u3",
                    "in_place_day7": True,
                    "removed_by_user": False,
                    "removed_reason": None,
                },
                {"id": "a1", "uploaded_by_trail": True},
                {"id": "a2", "uploaded_by_trail": False},
            )
        ),
        encoding="utf-8",
    )
    result = benchmark.run_suite(
        "replay", SPEC, _run(tmp_path, region=False, replay_labels=labels, replay_outcomes=outcomes)
    )
    assert result["status"] == "ok", result
    fields = result["fields"]
    assert fields["uploads"] == 4 and fields["hand_added"] == 2
    assert fields["matched"] == 5 and fields["unmatched"] == 1
    assert fields["automatic_uploads_in_place_day7"] == 0.6667
    assert fields["uploads_removed_not_work"] == 0.3333
    assert fields["hand_added_already_uploaded"] == 0.5
    assert result["targets"]["automatic_uploads_in_place_day7"]["met"] is False


def test_replay_rejects_a_label_without_a_kind() -> None:
    with pytest.raises(ValueError, match="kind must be one of"):
        replay.validate_label({"id": "x", "kind": "bookmark"})


def test_replay_rejects_an_upload_without_a_work_verdict() -> None:
    with pytest.raises(ValueError, match="work: true or false"):
        replay.validate_label({"id": "x", "kind": "upload"})


def test_judge_reports_a_miss_and_an_unmeasured_target() -> None:
    suite = {
        "targets": {
            "a": {"op": "<=", "value": 5, "objective": "O1"},
            "b": {"op": ">=", "value": 1, "objective": "O2"},
        }
    }
    verdicts = benchmark.judge(suite, {"a": 7})
    assert verdicts["a"]["met"] is False
    assert verdicts["b"]["met"] is None and verdicts["b"]["measured"] is None


def test_percentile_is_nearest_rank_and_regression_needs_a_baseline() -> None:
    assert benchmark.percentile([1.0, 2.0, 3.0, 4.0, 100.0], 95) == 100.0
    assert benchmark.percentile([], 95) is None
    assert benchmark.regression(100.0, 104.0) == 4.0
    assert benchmark.regression(None, 104.0) is None


def test_main_writes_the_report_and_exits_zero_without_a_region(tmp_path: Path) -> None:
    out = tmp_path / "report.json"
    code = benchmark.main(["--suite", "gates,replay", "--scale", "tiny", "--out", str(out)])
    assert code == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["suites"]["gates"]["status"] == "ok"
    assert report["suites"]["replay"]["status"] == "not_run"


def test_unknown_suite_is_refused() -> None:
    with pytest.raises(SystemExit):
        benchmark.selected(SPEC, "o1,nope")


def test_the_sign_in_suite_reads_the_rescue_with_a_personal_key(tmp_path: Path) -> None:
    result = benchmark.run_suite("sign_in_sites", SPEC, _run(tmp_path, people_tokens=["k"]))
    assert result["status"] == "ok", result
    fields = result["fields"]
    assert fields["job_share"] == 1.0 and fields["rescue_share"] == 1.0
    assert isinstance(fields["rescue_seconds"], float)
    blank = benchmark.run_suite("sign_in_sites", SPEC, _run(tmp_path))["fields"]
    assert blank["rescue_share"] is None and blank["job_share"] is None
