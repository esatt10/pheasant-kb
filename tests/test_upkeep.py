from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pheasant.persistence import upkeep_tables
from pheasant.persistence.state_store import StateStore
from pheasant.persistence.upkeep_tables import stamp
from pheasant.sync.engine import SyncEngine
from pheasant.upkeep import items, measure, preview, repairs, rules
from pheasant.upkeep.caretaker import FIRST_LOOK, Caretaker
from pheasant.upkeep.registry import Task
from tests.test_region_status import _config

PROTECTED = ("audit_events", "usage_daily", "answer_feedback")


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.config = _config(tmp_path)
        self.state = StateStore.from_config(self.config)
        self.now = datetime.now(UTC)
        self.asked: list[tuple[str, str]] = []
        self.media = Path(self.config.pheasant.state_path) / "media"
        self.graphs = Path(self.config.pheasant.state_path) / "graphs"
        upkeep_tables.save(self.state, FIRST_LOOK, {"until": stamp(self.now)})

    def caretaker(self, **values: Any) -> Caretaker:
        values.setdefault("resync", lambda source, mode: self.asked.append((source, mode)))
        return Caretaker(self.config, self.state, **values)

    def document(self, sha: str = "a" * 64, kind: str = "markdown", path: str = "note.md") -> None:
        self.source("docs")
        self.state.execute(
            "INSERT INTO artifacts(id, source_id, type, path, relative_path, sha256, size_bytes) "
            "VALUES(?,?,?,?,?,?,?)",
            (f"file:docs:{path}", "docs", kind, path, path, sha, 10),
        )

    def source(self, name: str, path: str | None = None) -> None:
        kb = self.config.knowledge_base_id
        moment = stamp(self.now)
        self.state.execute(
            "INSERT INTO knowledge_bases(id, name, created_at, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT DO NOTHING",
            (kb, kb, moment, moment),
        )
        self.state.execute(
            "INSERT INTO sources(id, knowledge_base_id, name, type, path, config_json, enabled) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            (
                name,
                self.config.knowledge_base_id,
                name,
                "markdown_folder",
                path or self.config.pheasant.workspace_root,
                "{}",
                1,
            ),
        )

    def image(self, letter: str, days_old: float = 3, size: int = 1000) -> Path:
        path = self.media / (letter * 2) / f"{letter * 64}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        when = (self.now - timedelta(days=days_old)).timestamp()
        os.utime(path, (when, when))
        return path

    def seen(self, days_ago: float) -> None:
        env = rules.Env(self.config, self.state, self.now - timedelta(days=days_ago))
        for rule in rules.HOLDS:
            rules.look(env, rule)

    def items(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.state.rows("SELECT * FROM upkeep_items ORDER BY id")]


@pytest.fixture()
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_an_unused_image_is_held_after_two_looks_a_day_apart(world: World) -> None:
    world.document()
    unused = world.image("b")
    kept = world.image("a")
    world.caretaker().round()
    assert unused.exists()
    assert [item["state"] for item in world.items()] == [items.UNUSED]
    world.state.execute(
        "UPDATE upkeep_items SET first_seen_at=?", (stamp(world.now - timedelta(days=1.1)),)
    )
    report = world.caretaker().round()
    assert report["held"] == 1
    assert not unused.exists() and kept.exists()
    held = world.items()[0]
    assert held["state"] == items.HELD
    assert Path(held["held_path"]).read_bytes() == b"x" * 1000
    left = datetime.fromisoformat(held["remove_after"]) - world.now
    assert timedelta(days=13, hours=23) < left < timedelta(days=14, hours=1)


def _held(world: World, letter: str = "b") -> dict[str, Any]:
    world.document()
    world.image(letter)
    world.seen(1.1)
    world.caretaker().round()
    found = world.items()[0]
    assert found["state"] == items.HELD
    return found


def test_restoring_twice_is_the_same_as_once_and_the_item_stays(world: World) -> None:
    held = _held(world)
    first = items.restore(world.state, held["id"], "sam")
    again = items.restore(world.state, held["id"], "sam")
    assert first["state"] == again["state"] == items.RESTORED
    assert Path(held["path"]).exists() and not Path(held["held_path"]).exists()
    world.seen(1.1)
    world.caretaker().round()
    assert Path(held["path"]).exists()
    receipts = world.state.rows(
        "SELECT action, actor FROM audit_events WHERE action LIKE ?", ("upkeep.%",)
    )
    assert [(r["action"], r["actor"]) for r in receipts] == [
        ("upkeep.held", "upkeep"),
        ("upkeep.restored", "sam"),
    ]


def test_an_item_something_refers_to_again_goes_back_by_itself(world: World) -> None:
    held = _held(world)
    world.document("b" * 64, "image", "photo.png")
    world.caretaker().round()
    assert Path(held["path"]).exists()
    assert world.items()[0]["state"] == items.RESTORED


def test_a_held_item_is_removed_after_its_date_with_a_receipt(world: World) -> None:
    held = _held(world)
    world.state.execute("UPDATE upkeep_items SET remove_after=?", (stamp(world.now),))
    report = world.caretaker().round()
    assert report["removed"] == 1
    assert not Path(held["held_path"]).exists() and not Path(held["path"]).exists()
    with pytest.raises(items.AlreadyRemovedError):
        items.restore(world.state, held["id"], "sam")
    row = world.state.rows("SELECT details_json FROM audit_events WHERE action='upkeep.removed'")
    assert '"bytes": 1000' in row[0]["details_json"]


def test_a_file_written_since_it_was_seen_is_never_held(world: World) -> None:
    world.document()
    path = world.image("b", days_old=0)
    world.seen(1.1)
    world.caretaker().round()
    assert path.exists() and not world.items()


def test_restore_never_replaces_a_newer_copy(world: World) -> None:
    held = _held(world)
    Path(held["path"]).write_bytes(b"newer")
    with pytest.raises(items.NewerCopyInPlaceError):
        items.restore(world.state, held["id"], "sam")
    assert Path(held["path"]).read_bytes() == b"newer" and Path(held["held_path"]).exists()


@pytest.mark.parametrize("moment", ["before_move", "after_move", "during_restore", "during_remove"])
def test_a_stop_at_any_point_leaves_the_file_in_place_or_restorable(
    world: World, moment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Killed(BaseException):
        pass

    def die(*_args: Any, **_values: Any) -> None:
        raise Killed

    world.document()
    path = world.image("b")
    world.seen(1.1)
    item = world.items()[0]
    real = os.replace
    if moment == "before_move":
        monkeypatch.setattr(items.os, "replace", die)
    elif moment == "after_move":

        def moved(a: Any, b: Any) -> None:
            real(a, b)
            raise Killed

        monkeypatch.setattr(items.os, "replace", moved)
    if moment in ("before_move", "after_move"):
        with pytest.raises(Killed):
            items.hold(world.state, item, 14, world.now)
    else:
        assert items.hold(world.state, item, 14, world.now)
        held = world.items()[0]
        if moment == "during_restore":
            monkeypatch.setattr(items.os, "replace", die)
            with pytest.raises(Killed):
                items.restore(world.state, item["id"], "sam")
        else:
            monkeypatch.setattr(items.Path, "unlink", die)
            with pytest.raises(Killed):
                items.remove(world.state, held)
    monkeypatch.undo()
    held_path = world.items()[0]["held_path"]
    assert path.exists() or Path(held_path).exists()
    items.recover(world.state)
    now_is = world.items()[0]
    if moment == "during_remove":
        assert now_is["state"] == items.REMOVED
    elif moment == "after_move":
        assert now_is["state"] == items.HELD
        items.restore(world.state, item["id"], "sam")
        assert path.exists()
    else:
        assert path.exists()


def test_nothing_is_cleared_or_held_in_an_existing_installations_first_week(world: World) -> None:
    world.state.execute("DELETE FROM upkeep_state")
    world.document()
    path = world.image("b")
    _events(world, 5, days_old=20)
    world.seen(1.1)
    report = world.caretaker().round()
    assert report["preview_until"] > stamp(world.now + timedelta(days=6))
    assert path.exists() and report["cleared"] == [] and report["held"] == 0
    assert world.state.rows("SELECT COUNT(*) AS n FROM sync_events")[0]["n"] == 5


def test_a_new_installation_needs_no_first_week(world: World) -> None:
    world.state.execute("DELETE FROM upkeep_state")
    assert world.caretaker().round()["preview_until"] is None


def _events(world: World, count: int, *, days_old: float, status: str = "healthy") -> None:
    world.source("docs")
    moment = stamp(world.now - timedelta(days=days_old))
    for number in range(count):
        world.state.execute(
            "INSERT INTO sync_events(id, source_id, event_type, status, started_at, finished_at) "
            "VALUES(?,?,?,?,?,?)",
            (f"{days_old:06.1f}-{number}-{status}", "docs", "incremental", status, moment, moment),
        )


def test_sync_events_are_counted_by_day_before_they_go(world: World) -> None:
    _events(world, 30, days_old=20)
    _events(world, 4, days_old=20, status="degraded")
    _events(world, 3, days_old=2)
    world.caretaker().round()
    assert world.state.rows("SELECT COUNT(*) AS n FROM sync_events")[0]["n"] == 3
    days = world.state.rows("SELECT status, runs FROM sync_event_days ORDER BY status")
    assert [(row["status"], row["runs"]) for row in days] == [("degraded", 4), ("healthy", 30)]


def test_the_latest_event_of_a_quiet_source_stays(world: World) -> None:
    _events(world, 1, days_old=200)
    world.caretaker().round()
    assert world.state.rows("SELECT COUNT(*) AS n FROM sync_events")[0]["n"] == 1


def test_history_keeps_the_newest_seven_days_and_four_weeks(world: World) -> None:
    folder = world.graphs / world.config.knowledge_base_id
    folder.mkdir(parents=True)
    for day in range(120):
        for hour in (3, 15):
            moment = (world.now - timedelta(days=day)).replace(hour=hour)
            name = moment.strftime("graph.%Y-%m-%dT%H%M%SZ.json.zst")
            (folder / name).write_bytes(b"x")
    from pheasant.persistence.graph_store import GraphStore

    before = GraphStore(world.graphs).list_snapshots(folder.name)
    assert len(before) == 240
    caretaker = world.caretaker()
    for _ in range(4):
        caretaker.round()
    left = GraphStore(world.graphs).list_snapshots(folder.name)
    assert len(left) == 12
    assert max(before) in left


def test_an_unfinished_temporary_file_goes_after_a_day(world: World) -> None:
    old, new = world.media / "aa" / "x.partial", world.media / "aa" / "y.partial"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"x")
    new.write_bytes(b"x")
    then = time.time() - 2 * 86400
    os.utime(old, (then, then))
    world.caretaker().round()
    assert not old.exists() and new.exists()


def test_a_clone_goes_only_when_no_source_reads_it(world: World) -> None:
    root = Path(world.config.pheasant.state_path) / "sources"
    for name in ("gone", "used", "by-path"):
        (root / name / ".git").mkdir(parents=True)
    world.source("used")
    world.source("other", str(root / "by-path"))
    env = rules.Env(world.config, world.state, world.now)
    assert [Path(p).name for p in rules.unused_clones(env, root, {})] == ["gone"]


def test_a_preview_changes_nothing_and_its_id_moves_with_the_list(world: World) -> None:
    world.document()
    path = world.image("b")
    world.seen(1.1)
    env = rules.Env(world.config, world.state, world.now.replace(microsecond=0))
    first = preview.build(env)
    assert first["to_hold"] and path.exists()
    assert preview.build(env)["id"] == first["id"]
    _events(world, 3, days_old=20)
    assert preview.build(env)["id"] != first["id"]
    assert world.caretaker().apply(first["id"])["changed"] is True
    assert path.exists()
    done = world.caretaker().apply(preview.build(env)["id"])
    assert done["held"] == 1 and not path.exists()


def test_a_stuck_request_is_asked_again_and_ends_as_one_item(world: World) -> None:
    world.source("docs")
    env = rules.Env(world.config, world.state, world.now)
    for day_try in range(5):
        _claimed(world, f"r{day_try}", minutes=20 - day_try)
        repairs.stuck_requests(env, lambda s, m: world.asked.append((s, m)))
    assert world.asked == [("docs", "incremental")] * 3
    waiting = repairs.open_repairs(world.state, repairs.NEEDS_YOU)
    assert len(waiting) == 1 and waiting[0]["tries"] == 3


def _claimed(world: World, request_id: str, *, minutes: float) -> None:
    moment = (world.now - timedelta(minutes=minutes)).isoformat()
    world.state.execute(
        "INSERT INTO sync_requests(id, task_id, source_id, mode, state, requested_at, claimed_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (request_id, request_id, "docs", "incremental", "claimed", moment, moment),
    )


def test_a_stuck_request_a_later_sync_covered_is_only_closed(world: World) -> None:
    world.source("docs")
    _claimed(world, "r", minutes=20)
    _events(world, 1, days_old=0)
    repairs.stuck_requests(
        rules.Env(world.config, world.state, world.now), lambda s, m: world.asked.append((s, m))
    )
    assert not world.asked
    assert world.state.rows("SELECT state FROM sync_requests")[0]["state"] == "finished"


def test_a_fresh_claim_is_left_alone(world: World) -> None:
    world.source("docs")
    _claimed(world, "r", minutes=5)
    assert measure.stuck_requests(world.state, 10, world.now) == []


def test_missing_search_rows_are_found_and_rebuilt_by_repairing_one_source(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)
    engine = SyncEngine(world.config)
    engine.sync_source("docs", "full")
    assert repairs.differing_sources(engine.state) == {}
    engine.state.execute("DELETE FROM chunks_fts WHERE source_id='docs'")
    engine.state.execute(
        "DELETE FROM graph_nodes_fts WHERE node_id IN (SELECT node_id FROM graph_nodes_fts "
        "WHERE source_id='docs' LIMIT 1)"
    )
    env = rules.Env(world.config, engine.state, world.now)
    repairs.compare_counts(env, lambda s, m: world.asked.append((s, m)))
    assert world.asked == [("docs", "repair")]
    engine.sync_source("docs", "repair")
    assert repairs.differing_sources(engine.state) == {}
    repairs.compare_counts(env, lambda s, m: world.asked.append((s, m)))
    assert not repairs.open_repairs(engine.state)


def test_one_failing_task_never_skips_the_round(world: World) -> None:
    ran: list[str] = []

    def broken() -> None:
        raise RuntimeError("no")

    caretaker = world.caretaker(
        tasks=[Task("a", "A", broken), Task("b", "B", lambda: ran.append("b"))]
    )
    _events(world, 3, days_old=20)
    caretaker.round()
    assert ran == ["b"]
    assert world.state.rows("SELECT COUNT(*) AS n FROM sync_events")[0]["n"] <= 1
    held = upkeep_tables.load(world.state, "problems")["items"]
    assert [entry["id"] for entry in held] == ["a"]


def test_turned_off_it_still_runs_the_tasks_that_were_there_before(world: World) -> None:
    world.config.upkeep.enabled = False
    ran: list[str] = []
    _events(world, 3, days_old=20)
    world.caretaker(tasks=[Task("b", "B", lambda: ran.append("b"))]).round()
    assert ran == ["b"]
    assert world.state.rows("SELECT COUNT(*) AS n FROM sync_events")[0]["n"] == 3


def test_a_task_that_needs_the_sync_lock_gives_way(world: World) -> None:
    import threading

    lock, ran = threading.Lock(), []
    caretaker = world.caretaker(
        sync_lock=lock, tasks=[Task("m", "M", lambda: ran.append(1), needs_sync_lock=True)]
    )
    with lock:
        caretaker.round()
    assert ran == []
    caretaker.round()
    assert ran == [1]


def test_a_round_never_touches_the_protected_tables(world: World) -> None:
    held = _held(world)
    before = {t: world.state.rows(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"] for t in PROTECTED}
    _events(world, 50, days_old=40)
    world.state.execute("UPDATE upkeep_items SET remove_after=?", (stamp(world.now),))
    world.caretaker().round()
    after = {t: world.state.rows(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"] for t in PROTECTED}
    assert after["usage_daily"] == before["usage_daily"]
    assert after["answer_feedback"] == before["answer_feedback"]
    assert after["audit_events"] > before["audit_events"]
    assert held


def test_a_request_from_another_process_is_answered(world: World) -> None:
    held = _held(world)
    world.state.execute(
        "INSERT INTO upkeep_requests(id, action, data_json, actor, state, requested_at) "
        "VALUES('q','restore',?,'sam','asked',?)",
        (f'{{"id": "{held["id"]}"}}', stamp()),
    )
    assert world.caretaker().requests() == 1
    row = world.state.rows("SELECT state, result_json FROM upkeep_requests")[0]
    assert row["state"] == "done" and Path(held["path"]).exists()


def test_a_workspace_with_much_to_do_leaves_the_others_their_turn(world: World) -> None:
    world.document()
    caretaker = world.caretaker()
    world.config.upkeep.turn_seconds = 0.0
    for number, kb in enumerate(("a", "b", "c")):
        world.state.execute(
            "INSERT INTO upkeep_items(id, rule, kb_id, label, path, root, bytes, reason, state, "
            "first_seen_at, checked_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (str(number), "media", kb, "x", f"/x/{kb}", "/x", 1, "x", "unused", "2020", "2020"),
        )
    caretaker.move_items(caretaker.env(), time.monotonic() + 5, {"held": 0, "removed": 0})
    assert upkeep_tables.load(world.state, "turns")["last"] == "c"


def test_the_watchdog_ends_a_frozen_process_three_times_an_hour_at_most(
    world: World, tmp_path: Path
) -> None:
    from pheasant.deployment.watchdog import Watchdog

    world.config.upkeep.restart_when_stuck = True
    left: list[int] = []

    def frozen() -> None:
        raise TimeoutError

    def dog(ask: Any = frozen) -> Watchdog:
        return Watchdog(
            world.config,
            world.state,
            "graph",
            ask=ask,
            leave=lambda: left.append(1),
            notes=tmp_path / "restarts.json",
        )

    for _ in range(5):
        watchdog = dog()
        for _ in range(3):
            watchdog.check()
    assert len(left) == 3
    dog().report()
    row = world.state.rows("SELECT entity_id FROM audit_events WHERE action='upkeep.restarted'")
    assert [entry["entity_id"] for entry in row] == ["graph"]
    well = dog(lambda: None)
    well.failures = 2
    well.check()
    assert well.failures == 0


def test_a_frozen_server_really_exits(tmp_path: Path) -> None:
    script = (
        "import time\n"
        "from types import SimpleNamespace as N\n"
        "from pathlib import Path\n"
        "from pheasant.config.schema import PheasantConfig\n"
        "from pheasant.deployment import watchdog\n"
        "watchdog.CHECK_SECONDS = 0.1; watchdog.START_GRACE_SECONDS = 0; "
        "watchdog.ANSWER_SECONDS = 0.2\n"
        "import socket\n"
        "s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(5)\n"
        "c = PheasantConfig(); c.server.port = s.getsockname()[1]\n"
        "c.upkeep.restart_when_stuck = True\n"
        f"watchdog.Watchdog(c, None, 'api', notes=Path({str(tmp_path / 'n.json')!r})).start()\n"
        "time.sleep(30)\n"
    )
    done = subprocess.run([sys.executable, "-c", script], timeout=60, check=False)
    assert done.returncode == 70


def test_a_restored_note_is_not_archived_again(tmp_path: Path) -> None:
    from pheasant.artifacts.maintenance import _restored_by_a_person

    world = World(tmp_path)
    note = tmp_path / "records" / "n.md.archived"
    world.state.execute(
        "INSERT INTO upkeep_items(id, rule, label, path, root, bytes, reason, state, "
        "first_seen_at, checked_at, actor) VALUES('n','archived_notes','n',?,?,1,'x',"
        "'restored','2020','2020','sam')",
        (str(note), str(note.parent)),
    )
    engine = SimpleNamespace(state=world.state)
    assert _restored_by_a_person(engine) == {str(note).removesuffix(".archived")}
