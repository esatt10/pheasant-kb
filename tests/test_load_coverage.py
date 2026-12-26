from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pheasant.services import ServiceContext, address_check, coverage, run_preview, sync_wait
from pheasant.services.errors import InvalidRequest
from pheasant.services.quick_add import AddTargetRequest, add_many
from pheasant.sync import failures, lanes, meaning
from pheasant.targets import TargetError
from tests.conftest import make_vector_engine, run_sync


def _context(engine: Any) -> ServiceContext:
    return ServiceContext(config=engine.config, state=engine.state, searcher=None, engine=engine)


@pytest.fixture
def region(tmp_path: Path) -> Any:
    engine = make_vector_engine(tmp_path)
    engine.embeds_later = True
    return SimpleNamespace(engine=engine, context=_context(engine))


def _wait(region: Any, until: str | None, timeout: float = 0) -> dict[str, Any]:
    request = sync_wait.WaitRequest("notes", timeout_seconds=timeout, until=until)
    return sync_wait.wait_for_sync(region.context, request)


def test_words_are_ready_while_meaning_catches_up(region: Any) -> None:
    run_sync(region.engine, source_name="notes", mode="full")
    held = coverage.one(region.context, "notes")["coverage"]
    assert held["words"]["state"] == "ready" and held["words"]["percent"] == 100
    assert held["meaning"]["state"] == "loading" and held["meaning"]["percent"] == 0
    behind = coverage.loading(region.context, region.engine.config.knowledge_base_id)
    assert [item["source"] for item in behind] == ["notes"]

    words = _wait(region, "words")
    assert not words["timed_out"] and words["receipt"]["passages"] > 0
    assert _wait(region, "meaning")["timed_out"]
    assert "until" not in _wait(region, None)

    catcher = meaning.Catcher(region.engine)
    while catcher.round():
        pass
    done = _wait(region, "meaning")
    assert not done["timed_out"] and done["coverage"]["meaning"]["percent"] == 100
    assert done["receipt"]["meaning_seconds"] is not None
    assert coverage.loading(region.context, region.engine.config.knowledge_base_id) == []


def test_a_note_about_loading_sources_is_only_added_when_one_is_behind(region: Any) -> None:
    kb = region.engine.config.knowledge_base_id
    assert coverage.attach(region.context, {}, kb) == {}
    run_sync(region.engine, source_name="notes", mode="full")
    payload = coverage.attach(region.context, {}, kb)
    assert payload["loading"][0]["source"] == "notes"
    assert coverage.attach(region.context, {}, kb, only=["other"]) == {}
    assert coverage.attach(region.context, {}, kb, exclude=["notes"]) == {}


def test_a_pause_says_why(region: Any) -> None:
    run_sync(region.engine, source_name="notes", mode="full")
    source = region.engine.config.sources[0]
    for _ in range(3):
        failures.note(region.engine.state, source, "notes", "repository not found")
    waiting = coverage.one(region.context, "notes")["waiting_for"]
    assert waiting["reason"] == "failed" and waiting["cause"] == "not_found" and waiting["fix"]


def test_an_unknown_stage_is_refused(region: Any) -> None:
    with pytest.raises(InvalidRequest, match="until must be one of"):
        _wait(region, "vectors")


def _repository(folder: Path) -> str:
    folder.mkdir()
    (folder / "README.md").write_text("# A", encoding="utf-8")
    (folder / "logo.bin").write_bytes(b"\x00")
    run = ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "a"]):
        subprocess.run([*run, *args], check=True, capture_output=True)
    return str(folder)


def test_addresses_are_checked_before_they_are_added(
    region: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = Path(region.engine.config.sources[0].path)
    answers = {
        "https://github.com/o/gone": TargetError(
            "could not read Username for 'https://github.com'"
        ),
        "https://github.com/o/slow": TargetError("https://github.com/o/slow timed out after 3s"),
    }

    def reachable(target: Any, *, timeout: float) -> None:
        raise answers[str(target.clone_url).removesuffix(".git")]

    monkeypatch.setattr("pheasant.targets.reachable", reachable)
    request = run_preview.SyncPreviewRequest(
        targets=(str(good), *answers, str(tmp_path / "vector-workspace" / "missing"))
    )
    found = run_preview.preview(region.context, request)["addresses"]
    assert [one["readable"] for one in found] == [True, False, True, False]
    assert found[0]["files"] == len(list(good.rglob("*.md")))
    span = found[0]["estimate"]["words_seconds"]
    assert 0 < span["low"] < span["high"]
    assert found[1]["reason"] == "not_found" and found[1]["fix"] == "edit"
    assert found[2]["unchecked"] is True


def test_only_unreadable_addresses_are_refused(region: Any, tmp_path: Path) -> None:
    folder = tmp_path / "vector-workspace" / "more"
    folder.mkdir()
    (folder / "a.md").write_text("# More\n\nText.", encoding="utf-8")
    missing = str(folder / "missing")
    done = add_many(region.context, AddTargetRequest(target=""), [str(folder), missing])
    assert [source["name"] for source in done["sources"]] == ["more"]
    assert [one["address"] for one in done["refused"]] == [missing]
    assert lanes.first_load_size(region.engine.state, "more") == 1


def test_files_are_counted_without_reading_them(tmp_path: Path) -> None:
    from pheasant.targets import ResolvedTarget

    remote = _repository(tmp_path / "origin")
    target = ResolvedTarget("r", "repository", "/x", "", clone_url=remote, clone_path="/x")
    from pheasant import targets

    original = targets.validate_clone_url
    targets.validate_clone_url = lambda url: url
    try:
        targets.reachable(target, timeout=20)
        paths = targets.listed_files(target, tmp_path / "bare", timeout=20)
    finally:
        targets.validate_clone_url = original
    assert sorted(paths) == ["README.md", "logo.bin"]
    assert [path for path in paths if address_check._indexed(path)] == ["README.md"]


def test_a_pack_export_can_wait_for_meaning(region: Any) -> None:
    run_sync(region.engine, source_name="notes", mode="full")
    behind = coverage.meaning_behind(region.context, ["notes"])
    assert behind[0]["source"] == "notes" and behind[0]["passages"] > 0
    assert coverage.meaning_behind(region.context, ["notes"], vectors=False) == []
    catcher, noted = meaning.Catcher(region.engine), []

    def pay(left: int) -> None:
        noted.append(left)
        catcher.round()

    coverage.settle(region.context, ["notes"], pay, every=0, at_most=20)
    assert noted and coverage.meaning_behind(region.context, ["notes"]) == []
