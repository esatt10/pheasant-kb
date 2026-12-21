from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("pheasant_capture")

from pheasant_capture import watch  # noqa: E402


def _poster(sent: list[dict[str, Any]]):
    def post(body: dict[str, Any]) -> dict[str, Any]:
        sent.append(body)
        return {"received": len(body["events"]), "kept": 0}

    return post


def test_trail_mode_reports_new_and_changed_files_once(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_bytes(b"# Alpha\n\nAlpha notes.\n")
    (tmp_path / "skip.bin").write_bytes(b"\x00\x01")
    sent: list[dict[str, Any]] = []
    watch.trail_once(tmp_path, _poster(sent), "kb")
    assert len(sent) == 1 and sent[0]["origin"] == "folder" and sent[0]["knowledge_base"] == "kb"
    event = sent[0]["events"][0]
    assert event["url"].startswith("file:") and event["markdown"].startswith("# Alpha")
    assert event["id"].startswith("a.md:") and event["at"] > 0
    watch.trail_once(tmp_path, _poster(sent))
    assert len(sent) == 1
    (tmp_path / "a.md").write_bytes(b"# Alpha\n\nAlpha notes, revised.\n")
    watch.trail_once(tmp_path, _poster(sent))
    assert len(sent) == 2 and sent[1]["events"][0]["id"] != event["id"]


def test_trail_batches_hold_at_most_500_events(tmp_path: Path) -> None:
    for n in range(7):
        (tmp_path / f"n{n}.txt").write_bytes(f"note {n}".encode())
    sent: list[dict[str, Any]] = []
    watch.trail_once(tmp_path, _poster(sent), batch=3)
    assert [len(b["events"]) for b in sent] == [3, 3, 1]


def test_the_watcher_service_calls_on_change_instead_of_syncing(tmp_path: Path) -> None:
    sent: list[dict[str, Any]] = []
    service = watch.watch_trail(tmp_path, _poster(sent))
    assert service.engine is None and service.watchable_sources()
    (tmp_path / "b.md").write_bytes(b"# Beta\n")
    service._sync_one("trail-folder")
    assert sent and sent[0]["events"][0]["title"] == "b"


def test_watch_trail_once_posts_to_trail_events_with_the_personal_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "c.md").write_bytes(b"# Gamma\n")
    seen: dict[str, Any] = {}

    def poster(region: str, token: str | None, route: str = "/captures"):
        seen.update(region=region, token=token, route=route)
        return lambda body: {"received": len(body["events"]), "kept": 1}

    monkeypatch.setattr(watch, "http_poster", poster)
    monkeypatch.setenv("PHEASANT_PERSONAL_KEY", "pk_test")
    args = SimpleNamespace(
        folder=str(tmp_path),
        region="http://127.0.0.1:9",
        token_env="PHEASANT_API_TOKEN",
        key_env="PHEASANT_PERSONAL_KEY",
        knowledge_base=None,
        interval=0.5,
        once=True,
        trail=True,
    )
    assert watch.run(args) == 0
    assert seen == {"region": "http://127.0.0.1:9", "token": "pk_test", "route": "/trail/events"}
