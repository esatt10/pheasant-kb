from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.deployment import host_check, memory_plan
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import upkeep_tables
from pheasant.persistence.upkeep_tables import stamp
from pheasant.services import upkeep, upkeep_rules
from pheasant.services.upkeep_errors import PersonNeeded
from pheasant.sync import limits
from pheasant.upkeep import items, pressure
from pheasant.upkeep.caretaker import FIRST_LOOK
from tests.test_upkeep import World

GB = 1024**3


class Region(World):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        self.app = create_app(self.config)
        self.client = TestClient(self.app)
        self.config = self.app.state.config
        self.state = self.app.state.state
        self.keeper = upkeep_rules.caretaker(self.app.state, self.config)

    def held(self) -> dict[str, Any]:
        self.document()
        self.image("b")
        self.seen(1.1)
        self.keeper.round()
        return self.items()[0]

    def answering(self) -> Any:
        import threading

        stop = threading.Event()

        def run() -> None:
            while not stop.wait(0.05):
                self.keeper.requests()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()

        class Answering:
            def __enter__(self) -> None:
                return None

            def __exit__(self, *_exc: Any) -> None:
                stop.set()
                thread.join()

        return Answering()


@pytest.fixture()
def region(tmp_path: Path) -> Region:
    return Region(tmp_path)


def test_every_task_an_old_timer_ran_still_runs(region: Region) -> None:
    ids = {task.id for task in region.keeper.all_tasks([])}
    assert {
        "retention",
        "job_history",
        "knowledge_bases",
        "packs_opened",
        "agent_tasks",
        "exports",
        "sign_in_tokens",
        "sync_requests",
        "timings",
        "past_versions",
        "kept_answers",
        "memory",
        "groups",
        "accounts",
        "activity_log",
    } <= ids
    region.keeper.round()
    assert upkeep_tables.load(region.state, "problems")["items"] == []


def test_the_status_keeps_its_fields_and_adds_health(region: Region) -> None:
    region.keeper.look()
    upkeep.forget()
    status = region.client.get("/region/status").json()
    assert {"status", "components", "health", "memory", "disks", "storage", "stuck"} <= set(status)
    assert status["health"] == "healthy" and status["health_label"] == "Healthy"
    assert status["disks"][0]["percent"] == 30.0
    assert {kind["kind"] for kind in status["storage"]} >= {"documents", "history"}
    over_mcp = PheasantTools(region.config).get_region_status(region.config.knowledge_base_id)
    assert over_mcp["health"] == status["health"] and over_mcp["storage"] == status["storage"]


def test_the_status_answers_from_memory_with_the_database_down(
    region: Region, monkeypatch: pytest.MonkeyPatch
) -> None:
    region.keeper.look()
    upkeep.forget()
    first = region.client.get("/region/status").json()
    monkeypatch.setattr(upkeep, "_read", lambda context: (_ for _ in ()).throw(OSError()))
    components = [{"name": "database", "label": "Database", "state": "unavailable"}]
    began = time.perf_counter()
    down = upkeep.health(region.app.state.services, components)
    assert time.perf_counter() - began < 0.2
    assert down["health"] == "needs_you"
    assert first["measured_at"]


def test_a_preview_then_apply_on_both_surfaces(region: Region) -> None:
    region.document()
    path = region.image("b")
    region.seen(1.1)
    shown = region.client.post("/region/upkeep/run", json={}).json()
    assert shown["applied"] is False and path.exists()
    assert [item["rule"] for item in shown["to_hold"]] == ["media"]
    assert "stay" in shown["message"]
    tools = PheasantTools(region.config)
    kb = region.config.knowledge_base_id
    assert tools.region_upkeep(kb)["to_hold"][0]["bytes"] == shown["to_hold"][0]["bytes"]
    with pytest.raises(PersonNeeded, match="/admin/health"):
        tools.region_upkeep(kb, "apply")
    refused = region.client.post("/region/upkeep/run", json={"apply": True})
    assert refused.status_code == 400
    with region.answering():
        done = region.client.post(
            "/region/upkeep/run", json={"apply": True, "preview_id": shown["id"]}
        ).json()
        assert done["applied"] is True and done["held"] == 1
        assert not path.exists()
        again = region.client.post(
            "/region/upkeep/run", json={"apply": True, "preview_id": shown["id"]}
        ).json()
        assert again["changed"] is True
        listed = tools.region_upkeep(kb, "held")
        assert len(listed["held"]) == 1
        back = tools.region_upkeep(kb, "restore", listed["held"][0]["id"])
        assert back["state"] == "restored"
    assert path.exists()


def test_restore_and_remove_over_http(region: Region) -> None:
    held = region.held()
    with region.answering():
        url = f"/region/upkeep/holds/{held['id']}"
        first = region.client.post(f"{url}/restore")
        again = region.client.post(f"{url}/restore")
        assert first.status_code == again.status_code == 200
        assert again.json()["state"] == "restored"
        assert Path(held["path"]).exists()
    assert region.client.post("/region/upkeep/holds/nothing/restore").status_code == 404
    found = region.client.get("/region/upkeep").json()
    assert [entry["action"] for entry in found["receipts"]] == ["restored", "held"]
    assert found["restored"][0]["id"] == held["id"]
    assert found["rules"] and found["kept"]


def test_a_held_item_can_be_removed_early_by_a_person(region: Region) -> None:
    held = region.held()
    with region.answering():
        done = region.client.delete(f"/region/upkeep/holds/{held['id']}").json()
    assert done["state"] == items.REMOVED
    assert not Path(held["held_path"]).exists()
    assert region.client.post(f"/region/upkeep/holds/{held['id']}/restore").status_code == 410


@pytest.mark.parametrize(
    ("free", "level"),
    [(300, pressure.OK), (150, pressure.TIDY), (90, pressure.PAUSE), (40, pressure.REFUSE)],
)
def test_the_disk_levels(
    region: Region, monkeypatch: pytest.MonkeyPatch, free: int, level: str
) -> None:
    _free(monkeypatch, free)
    assert pressure.disk_level(region.config)[0] == level


def _free(monkeypatch: pytest.MonkeyPatch, free: float, total: float = 1000) -> None:
    monkeypatch.setattr(pressure, "_usage", lambda path: (1, int(total * GB), int(free * GB)))
    pressure._disks = None


def test_a_level_lifts_five_points_lower(region: Region, monkeypatch: pytest.MonkeyPatch) -> None:
    _free(monkeypatch, 90)
    assert pressure.disk_level(region.config)[0] == pressure.PAUSE
    _free(monkeypatch, 120)
    assert pressure.disk_level(region.config)[0] == pressure.PAUSE
    _free(monkeypatch, 160)
    assert pressure.disk_level(region.config)[0] == pressure.TIDY


def test_a_full_disk_refuses_new_content_and_still_searches(
    region: Region, monkeypatch: pytest.MonkeyPatch
) -> None:
    region.app.state.engine.sync_source("docs", "full")
    _free(monkeypatch, 4)
    saved = region.client.post(
        "/artifacts", json={"title": "A", "kind": "report", "content": "text"}
    )
    assert saved.status_code == 507
    assert "DISK_FULL" in saved.text and "still ask" in saved.text
    export = region.client.post("/sources/docs/exports", json={})
    assert export.status_code == 507
    assert region.client.post("/search", json={"query": "awake"}).json()["results"]
    status = region.client.get("/region/status").json()
    assert status["health"] == "needs_you" and status["pressure"]["level"] == "refuse"
    assert status["pressure"]["message"].startswith("You can still ask and delete")
    blocked = limits.blocks(region.config, region.state, "incremental", "docs")
    assert blocked["reason"] == "disk almost full"


def test_a_filling_disk_pauses_large_loads_and_lets_small_changes_through(
    region: Region, monkeypatch: pytest.MonkeyPatch
) -> None:
    region.app.state.engine.sync_source("docs", "full")
    _free(monkeypatch, 90)
    assert limits.blocks(region.config, region.state, "incremental", "docs") is None
    assert limits.blocks(region.config, region.state, "full", "docs") is not None
    assert limits.blocks(region.config, region.state, "incremental", "new") is not None


def test_memory_eases_off_one_step_at_a_time(
    region: Region, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(pressure, "CGROUP", tmp_path)
    (tmp_path / "memory.max").write_text("1000")
    (tmp_path / "memory.stat").write_text("inactive_file 0\n")
    seen = []
    for used in (500, 850, 885, 915, 950):
        (tmp_path / "memory.current").write_text(str(used))
        pressure._memory = None
        seen.append(pressure.step(region.config))
    assert seen == [0, 1, 2, 3, 4]
    assert pressure.lanes(region.config, 4) == 2 and pressure.scaled(region.config, 4) == 2
    assert pressure.vectors_from_disk()


def test_a_slow_health_check_counts_as_pressure(region: Region) -> None:
    assert pressure.step(region.config) == 0
    pressure.note_slow_health()
    assert pressure.step(region.config) == 1


def test_syncs_wait_while_the_database_is_down(region: Region) -> None:
    assert pressure.database_answered(False) is True
    assert pressure.lanes(region.config, 4) == 0
    pressure.database_answered(True)
    assert pressure.lanes(region.config, 4) == 2


@pytest.mark.parametrize("gigabytes", [6.2, 7.7, 9.7, 16, 31, 64])
def test_memory_limits_fit_nine_tenths_of_the_machine(gigabytes: float) -> None:
    chosen = memory_plan.plan(int(gigabytes * GB))
    assert memory_plan.total_of(chosen) <= gigabytes * GB * 0.9
    assert chosen["WORKERS"] >= 1


def test_a_machine_that_is_too_small_is_told_so() -> None:
    with pytest.raises(memory_plan.MachineTooSmall, match="at least"):
        memory_plan.plan(4 * GB)


def test_limits_past_the_machine_need_a_person(
    region: Region, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal: 10171187 kB\nMemAvailable: 5000000 kB\n")
    monkeypatch.setattr(pressure, "MEMINFO", meminfo)
    monkeypatch.setenv(
        memory_plan.LIMITS_ENV,
        "postgres=3072m,nats=256m,api=4096m,graph=2560m,indexer=6144m,logger=1024m,workers=4*512m",
    )
    status = region.client.get("/region/status").json()
    assert status["memory_limits"]["percent"] > 100
    assert [need["kind"] for need in status["needs"]] == ["memory_limits"]
    settings = status["memory_limits"]["settings"]
    assert settings["PHEASANT_INDEXER_MEMORY"].endswith("m")


def test_the_host_check_only_prints_commands(tmp_path: Path) -> None:
    disk = tmp_path / "Docker" / "wsl" / "disk" / "docker_data.vhdx"
    disk.parent.mkdir(parents=True)
    disk.write_bytes(b"x")
    asked: list[list[str]] = []

    def run(command: list[str]) -> str:
        asked.append(command)
        if command[1] == "info":
            return str(16 * GB)
        if command[1] == "images":
            return "a\nb\n"
        return '{"Type":"Images","Size":"20.5GB","Reclaimable":"4GB (19%)"}\n'

    found = host_check.inspect(run, {"LOCALAPPDATA": str(tmp_path)})
    assert found["usage"]["Images"]["bytes"] == 20_500_000_000
    assert "docker image prune" in found["commands"]
    assert all(command[1] in ("info", "system", "images") for command in asked)
    assert any("nothing was run" in line for line in host_check.lines(found))


def test_measuring_and_removal_batches_stay_small_on_a_large_table(region: Region) -> None:
    region.source("docs")
    old = stamp(datetime.now(UTC) - timedelta(days=30))
    region.state.execute(
        "INSERT INTO sync_events(id, source_id, event_type, status, started_at, finished_at, "
        "details_json) SELECT 'e' || lpad(n::text, 9, '0'), 'docs', 'incremental', 'healthy', "
        "?, ?, repeat('x', 400) FROM generate_series(1, 100000) n",
        (old, old),
    )
    upkeep_tables.save(region.state, FIRST_LOOK, {"until": old})
    began = time.perf_counter()
    region.keeper.look()
    assert time.perf_counter() - began < 5
    region.config.upkeep.round_budget_seconds = 8
    region.keeper.round()
    assert region.state.rows("SELECT COUNT(*) AS n FROM sync_events")[0]["n"] < 100000
    assert region.keeper.longest_batch < 1.0
