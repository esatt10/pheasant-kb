from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import tarfile
import urllib.request
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from pheasant.cli_benchmarks import add_parser, handle
from pheasant.evaluation.public import drills, private_data, report
from pheasant.evaluation.public.region import throwaway
from pheasant.evaluation.public.run import SEARCH_SETS, counting_warnings, score_search
from pheasant.evaluation.public.scoring import interval, ndcg, paired, recall, summarize
from pheasant.evaluation.public.sets import (
    READERS,
    BenchmarkSet,
    ChangedDownload,
    Question,
    TermsRefused,
    load_manifest,
    load_set,
)
from pheasant.evaluation.public.vectors import serving
from tests.conftest import ADMIN_DSN_ENV, REPO_ROOT

SETS = REPO_ROOT / "benchmarks" / "public"
PLAIN_STORE = {"provider": "numpy"}
TOPICS = ("heron", "lantern", "quarry", "saffron", "tundra", "velvet", "walnut", "zephyr")


class WordVectors:
    dimensions = 64

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dimensions), np.float32)
        for row, text in enumerate(texts):
            for word in re.findall(r"[a-z0-9]+", text.lower()):
                out[row, int(hashlib.sha256(word.encode()).hexdigest(), 16) % 64] += 1.0
            out[row, 0] += 0.01
        return out / np.linalg.norm(out, axis=1, keepdims=True)


@pytest.fixture()
def vectors():
    model = WordVectors()
    with serving(model) as address:
        yield {"model": "words", "base_url": address, "dimensions": model.dimensions}


def _set(count: int = 40) -> BenchmarkSet:
    documents = {
        f"d{n}.md": f"# {TOPICS[n % 8].title()} report {n}\n\nThe {TOPICS[n % 8]} count for "
        f"station{n} was {n * 3} in the spring survey, and nothing else changed.\n"
        for n in range(count)
    }
    questions = tuple(
        Question(
            id=str(n),
            text=f"{TOPICS[n % 8]} count for station{n}",
            relevant={f"d{n}.md": 1},
            scored=n >= 4,
        )
        for n in range(count)
    )
    return BenchmarkSet(load_manifest(SETS / "scifact.json"), documents, questions)


def _manifest(tmp_path: Path, **changes: Any) -> Path:
    data = {
        "name": "tiny",
        "title": "Tiny",
        "ability": "Search",
        "reader": "scifact",
        "files": {},
        "homepage": "https://example.org",
        "license": {"name": "MIT", "url": "https://example.org", "commercial_use": True},
    }
    path = tmp_path / "tiny.json"
    path.write_text(json.dumps(data | changes), encoding="utf-8")
    return path


def test_ndcg_matches_the_worked_example() -> None:
    assert ndcg(["a", "b"], {"a": 1}) == 1.0
    assert ndcg(["b", "a"], {"a": 1}) == pytest.approx(0.6309, abs=1e-4)
    assert ndcg(["b"] * 10 + ["a"], {"a": 1}) == 0.0
    assert ndcg(["a"], {"a": 1, "c": 1}) == pytest.approx(0.6131, abs=1e-4)
    assert recall(["a", "x"], {"a": 1, "c": 1}) == 0.5


def test_a_comparison_is_made_question_by_question() -> None:
    before = {str(n): 0.5 for n in range(200)}
    after = {name: 0.4 if int(name) % 2 else 0.5 for name in before}
    change = paired(after | {"new": 1.0}, before)
    assert change is not None
    assert change["questions"] == 200
    assert change["difference"] == pytest.approx(-0.05)
    assert change["range"][0] < -0.05 < change["range"][1] < 0
    assert paired({"a": 1.0}, {"b": 1.0}) is None
    assert interval([0.3, 0.7, 0.9]) == interval([0.3, 0.7, 0.9])


@pytest.mark.parametrize(
    "terms",
    [{}, {"name": "CC BY-NC 4.0", "commercial_use": False}, {"name": "unknown"}],
)
def test_a_set_whose_terms_bar_commercial_use_is_refused(tmp_path: Path, terms: dict) -> None:
    with pytest.raises(TermsRefused):
        load_manifest(_manifest(tmp_path, license=terms))


def test_a_download_that_changed_is_refused_and_not_kept(tmp_path: Path) -> None:
    source = tmp_path / "source.json"
    source.write_text("[]", encoding="utf-8")
    manifest = load_manifest(
        _manifest(
            tmp_path,
            reader="presidio",
            files={"synth_dataset_v2.json": {"url": source.as_uri(), "sha256": "0" * 64}},
        )
    )
    with pytest.raises(ChangedDownload):
        load_set(manifest, tmp_path / "cache")
    assert [path for path in (tmp_path / "cache").rglob("*") if path.is_file()] == []


def test_questions_the_tuning_fixture_uses_are_marked_and_never_scored(tmp_path: Path) -> None:
    corpus = [{"doc_id": n, "title": f"T{n}", "abstract": [f"text {n}"]} for n in range(6)]
    claims = [
        {"id": n, "claim": f"claim {n}", "cited_doc_ids": [n], "evidence": {} if n == 0 else {n: 1}}
        for n in range(6)
    ]
    archive = tmp_path / "data.tar.gz"
    with tarfile.open(archive, "w:gz") as out:
        for name, rows in (("corpus", corpus), ("claims_dev", claims)):
            body = "\n".join(json.dumps(row) for row in rows).encode()
            entry = tarfile.TarInfo(f"data/{name}.jsonl")
            entry.size = len(body)
            out.addfile(entry, io.BytesIO(body))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    loaded = load_set(
        load_manifest(
            _manifest(
                tmp_path,
                files={"data.tar.gz": {"url": archive.as_uri(), "sha256": digest}},
                tuning_questions={"first_with_evidence": 2},
            )
        ),
        tmp_path / "cache",
    )
    assert {q.id for q in loaded.questions if not q.scored} == {"1", "2"}
    assert loaded.documents["3.md"] == "# T3\n\ntext 3\n"
    assert loaded.questions[3].relevant == {"3.md": 1}


def test_the_shipped_sets_are_pinned_and_hold_no_question_text() -> None:
    for path in sorted(SETS.glob("*.json")):
        if path.name in {"baseline.json", "vector-model.json"}:
            continue
        manifest = load_manifest(path)
        assert manifest.reader in READERS and manifest.name == path.stem
        for spec in manifest.files.values():
            assert re.fullmatch(r"[0-9a-f]{64}", spec["sha256"]) and spec["url"].startswith("https")
    saved = json.loads((SETS / "baseline.json").read_text(encoding="utf-8"))
    assert set(saved["search"]) == set(SEARCH_SETS)
    assert "worst_questions" not in json.dumps(saved)
    for found in saved["search"].values():
        assert len(found["mixed_by_question"]) == found["questions"]
        assert all(isinstance(score, float) for score in found["mixed_by_question"].values())


def test_the_saved_scores_belong_to_the_shipped_sets() -> None:
    saved = json.loads((SETS / "baseline.json").read_text(encoding="utf-8"))
    model = json.loads((SETS / "vector-model.json").read_text(encoding="utf-8"))
    assert saved["setup"]["vector_model"]["sha256"] == model["archive"]["sha256"]
    assert saved["setup"]["uncommitted_changes"] is False
    for name, found in saved["search"].items():
        files = load_manifest(SETS / f"{name}.json").files
        assert found["data"] == {file: spec["sha256"] for file, spec in files.items()}


def test_the_loopback_model_answers_in_both_encodings() -> None:
    model = WordVectors()
    expected = model.embed(["heron"])[0]
    with serving(model) as address:
        for encoding in ("float", "base64"):
            request = urllib.request.Request(
                f"{address}/embeddings",
                data=json.dumps({"input": "heron", "encoding_format": encoding}).encode(),
                headers={"content-type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=10) as answer:
                found = json.load(answer)["data"][0]["embedding"]
            if encoding == "base64":
                found = np.frombuffer(base64.b64decode(found), np.float32)
            assert np.allclose(found, expected)


def test_private_data_counts_what_stays_readable() -> None:
    def sample(text: str, value: str, kind: str) -> dict[str, Any]:
        start = text.index(value)
        return {"text": text, "spans": [{"type": kind, "start": start, "end": start + len(value)}]}

    found = private_data.score(
        (
            sample("My card is 4242 4242 4242 4242.", "4242 4242 4242 4242", "CREDIT_CARD"),
            sample("My card is 1111 2222 3333 4444.", "1111 2222 3333 4444", "CREDIT_CARD"),
            sample("Write to ana@example.org today.", "ana@example.org", "EMAIL_ADDRESS"),
            {"text": "Nothing to see at 4242 4242 4242 4242.", "spans": []},
        )
    )["kinds"]
    assert (found["card_number"]["marked"], found["card_number"]["in_the_clear"]) == (2, 1)
    assert found["card_number"]["wrongly_masked"] == 1
    assert found["card_number"]["masked_by_default"] is True
    assert found["email"]["in_the_clear"] == 0
    assert found["email"]["masked_by_default"] is False


def test_a_real_region_is_scored_and_leaves_nothing_behind(vectors: dict[str, Any]) -> None:
    chosen = _set()
    before = {name for name in os.environ if name.startswith("PHEASANT_BENCHMARK_")}
    with throwaway(
        os.environ[ADMIN_DSN_ENV], chosen.documents, vectors, store=PLAIN_STORE
    ) as region:
        region.sync("full")
        folder = region.folder
        assert region.size()["documents"] == len(chosen.documents)
        found = score_search(region, chosen)
    assert found["questions"] == 36
    assert found["with_tuning_questions"]["questions"] == 40
    assert set(found["mixed_by_question"]) == {str(n) for n in range(4, 40)}
    assert found["parts"]["words"]["ndcg_at_10"] > 0.9
    assert found["mixed_against_best_part"]["part"] in {"words", "vectors", "graph"}
    assert all("question" not in row for row in found["worst_questions"])
    assert not folder.exists()
    kept = {name for name in os.environ if name.startswith("PHEASANT_BENCHMARK_")} - before
    assert kept <= {"PHEASANT_BENCHMARK_LOCAL_KEY"}


def test_the_drills_run_against_a_region_that_enforces_access(vectors: dict[str, Any]) -> None:
    chosen = _set()
    documents, questions = drills.corpus(chosen, size=40)
    allowed = drills.grants(list(documents))
    with throwaway(
        os.environ[ADMIN_DSN_ENV], documents, vectors, readers=allowed, store=PLAIN_STORE
    ) as region:
        region.sync("full")
        access = drills.access(region, list(documents), questions, allowed, probes=4)
        changes = drills.changes(region, documents, questions, count=5)
    assert sum(access["forbidden_results"].values()) == 0
    assert access["found_by_someone_allowed"] == access["asked_of_someone_allowed"] > 0
    assert (changes["deleted"], changes["edited"]) == (5, 5)
    assert sum(changes["deleted_documents_returned"].values()) == 0
    assert sum(changes["old_text_returned"].values()) == 0
    assert changes["new_text_found"]["words"] == 5


def test_the_drills_can_fail(vectors: dict[str, Any]) -> None:
    documents, questions = drills.corpus(_set(), size=40)
    allowed = drills.grants(list(documents))
    hits = [{"relative_path": name, "text": text} for name, text in documents.items()]
    leaky = SimpleNamespace(
        search=lambda text, part, limit=50, person=None: hits, sync=lambda mode: 0.0
    )
    access = drills.access(leaky, list(documents), questions, allowed, probes=2)
    assert min(access["forbidden_results"].values()) > 0

    kept = SimpleNamespace(unlink=lambda: None, write_text=lambda *_a, **_k: None)
    leaky.folder = type("Folder", (), {"__truediv__": lambda self, name: kept})()
    changes = drills.changes(leaky, documents, questions, count=3)
    assert min(changes["deleted_documents_returned"].values()) > 0
    assert min(changes["old_text_returned"].values()) > 0


def _result(**scores: float) -> dict[str, Any]:
    by_question = {str(n): scores.get("mixed", 0.8) for n in range(50)}
    parts = {
        part: summarize({"q": ["a"]}, {"q": {"a": 1}}) for part in ("words", "vectors", "graph")
    }
    return {
        "setup": {
            "commit": "abc1234",
            "version": "9.9.9",
            "vector_model": {"name": "small", "dimensions": 4, "sha256": "f"},
            "postgres": "17",
            "cores": 4,
            "seconds": 1.0,
        },
        "search": {
            "scifact": {
                "ability": "Search over prose",
                "data": {"file": "1"},
                "questions": 50,
                "documents": 10,
                "parts": parts | {"mixed": parts["words"]},
                "mixed_against_best_part": {
                    "part": "words",
                    "difference": scores.get("gap", 0.0),
                    "range": [0.0, 0.0],
                },
                "mixed_by_question": by_question,
                "worst_questions": [],
            }
        },
        "drills": {
            "access": {
                "people": {"half": 0.5},
                "questions": 5,
                "forbidden_results": {"mixed": int(scores.get("leak", 0))},
                "short_answers": {"half": 0.0},
                "found_by_someone_allowed": 5,
            },
            "changes": {
                "deleted": 1,
                "edited": 1,
                "questions": 2,
                "deleted_documents_returned": {"mixed": 0},
                "old_text_returned": {"mixed": 0},
                "new_text_found": {"mixed": 1},
            },
        },
        "private_data": {
            "kinds": {
                "card_number": {"marked": 2, "in_the_clear": 0, "masked_by_default": True},
                "phone": {"marked": 9, "in_the_clear": 9, "masked_by_default": False},
            }
        },
    }


def _missed(result: dict[str, Any], earlier: dict[str, Any] | None = None) -> set[str]:
    result["compared_with"] = report.compare(result, earlier)
    return {gate.gate_id for gate in report.stops(result) if not gate.passed}


def test_the_stops_say_what_the_rules_say() -> None:
    assert _missed(_result()) == set()
    assert _missed(_result(leak=1)) == {"forbidden_results"}
    assert _missed(_result(gap=-0.02)) == set()
    assert _missed(_result(gap=-0.021)) == {"scifact_mixed_under_best_part"}
    assert _missed(_result(mixed=0.78), _result()) == {"scifact_clear_drop"}
    assert _missed(_result(mixed=0.795), _result()) == set()
    assert _missed(_result(mixed=0.9), _result()) == set()


def test_scores_from_another_model_or_another_file_are_not_compared() -> None:
    other = _result()
    other["setup"]["vector_model"] = {"name": "large", "dimensions": 8, "sha256": "e"}
    assert report.compare(_result(mixed=0.1), other)["sets"] == {"scifact": None}
    moved = _result()
    moved["search"]["scifact"]["data"] = {"file": "2"}
    assert report.compare(_result(mixed=0.1), moved)["sets"] == {"scifact": None}


def test_the_summary_reports_and_names_its_setup() -> None:
    result = _result(leak=3, gap=-0.1)
    result["compared_with"] = report.compare(result, _result())
    result["warnings"] = {"pheasant.search: something failed": 7}
    result["stops"] = [gate.as_dict() for gate in report.stops(result)]
    text = report.markdown(result)
    assert "3 forbidden results" in text and "`forbidden_results`" in text
    assert "-10.0 against words" in text and "+0.0 (+0.0 to +0.0)" in text
    assert "something failed | 7" in text
    assert "abc1234" in text and "No paid model was called" in text
    assert "worst_questions" not in report.saved(result)["search"]["scifact"]


def test_warnings_are_counted_and_the_log_is_left_as_it_was() -> None:
    log = logging.getLogger("pheasant")
    before = (log.propagate, list(log.handlers))
    with counting_warnings() as warnings:
        for number in range(3):
            logging.getLogger("pheasant.search.x").warning("attempt %d failed", number)
        logging.getLogger("pheasant.search.x").info("fine")
    assert dict(warnings.seen) == {"pheasant.search.x: attempt %d failed": 3}
    assert (log.propagate, list(log.handlers)) == before


@pytest.mark.parametrize("enforce", [False, True])
def test_the_command_only_reports_unless_told_to_enforce(
    enforce: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    import argparse

    from pheasant.evaluation.public import run as runner

    def fake(dsn: str, sets: Path, cache: Path, *, earlier: Any, enforce: bool, **_kw: Any) -> dict:
        result = _result(leak=1)
        result["compared_with"] = report.compare(result, earlier)
        result["stops"] = [gate.as_dict() for gate in report.stops(result, blocking=enforce)]
        return result

    monkeypatch.setattr(runner, "run", fake)
    parser = argparse.ArgumentParser()
    add_parser(parser.add_subparsers(dest="eval_command"))
    summary, out = tmp_path / "summary.md", tmp_path / "out.json"
    args = parser.parse_args(
        ["bench", "pr", "--dsn", "postgresql://x", "--sets", str(SETS)]
        + ["--baseline", str(tmp_path / "saved.json"), "--save-baseline"]
        + ["--summary", str(summary), "--out", str(out)]
        + (["--enforce"] if enforce else [])
    )
    assert handle(args) == (1 if enforce else 0)
    assert "forbidden_results" in summary.read_text(encoding="utf-8")
    assert json.loads(out.read_text(encoding="utf-8"))["setup"]["commit"] == "abc1234"
    assert (tmp_path / "saved.json").is_file()
    capsys.readouterr()


def test_a_set_with_two_relevant_documents_needs_both() -> None:
    chosen = replace(_set(8), questions=(Question("q", "x", {"d1.md": 1, "d2.md": 1}),))
    documents, _questions = drills.corpus(chosen, size=4)
    assert {"d1.md", "d2.md"} <= set(documents) and len(documents) == 4
