from __future__ import annotations

import importlib
import json
import time
from pathlib import Path
from typing import Any

import pytest

from pheasant.services import kb_scope
from tests.test_composed_kb_reads import Region, _doc, region  # noqa: F401
from tests.test_composed_packs import _call, _folder, _inspect, key  # noqa: F401

pytest.importorskip("duckdb")

LAUNCH = "/knowledge-bases/launch"


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    app_module = importlib.import_module("pheasant.api.app")
    held: dict[str, Any] = {}
    register = app_module.register_pack_routes

    def capture(app: Any, *, services: Any) -> None:
        held["services"] = services
        register(app, services=services)

    monkeypatch.setattr(app_module, "register_pack_routes", capture)
    return held


@pytest.fixture(autouse=True)
def in_process(services: dict[str, Any], region: Region) -> None:  # noqa: F811
    held = region.app.state

    def start(name: str, *_: Any) -> dict[str, Any]:
        held.engine.sync_source(name)
        kb_scope.invalidate()
        return {"status": "started"}

    object.__setattr__(services["services"].indexing, "start_sync", start)
    assert region.compose("shared", "launch").status_code == 200


def _job(region: Region, started: dict[str, Any], status: str = "succeeded") -> dict[str, Any]:  # noqa: F811
    for _ in range(300):
        job = _call(region, "shared", "GET", f"/jobs/{started['job_id']}")
        if job["status"] in ("succeeded", "failed"):
            assert job["status"] == status, job["error"]
            return job
        time.sleep(0.1)
    raise AssertionError("the job never finished")


def publish(region: Region, status: str = "succeeded", **body: Any) -> dict[str, Any]:  # noqa: F811
    return _job(region, _call(region, "shared", "POST", f"{LAUNCH}/publish", json=body), status)


def subscribe(region: Region, digest: str) -> str:  # noqa: F811
    body = {"pack": digest, "mode": "subscribe", "updates": "manual"}
    started = _call(region, "shared", "POST", "/knowledge-bases/packs/open", json=body)
    _job(region, started)
    return started["knowledge_base"]


def update(region: Region, kb: str) -> None:  # noqa: F811
    path = f"/knowledge-bases/{kb}/versions"
    _job(region, _call(region, "shared", "POST", path, json={"action": "update"}))


def held(region: Region, kb: str) -> dict[str, tuple[str, str]]:  # noqa: F811
    return {
        str(row["relative_path"]): (str(row["sha256"]), str(row["indexed_at"]))
        for row in region.state.rows(
            "SELECT relative_path, sha256, last_indexed_at AS indexed_at FROM artifacts "
            "WHERE source_id LIKE ?",
            (f"{kb}~%",),
        )
    }


def edit(region: Region, artifact: str, text: str) -> None:  # noqa: F811
    region.state.execute("UPDATE chunks SET text=? WHERE artifact_id=?", (text, artifact))
    region.state.execute("UPDATE artifacts SET sha256=? WHERE id=?", (text[:20], artifact))


def stop_sharing(region: Region, source: str) -> None:  # noqa: F811
    row = region.state.rows("SELECT config_json FROM sources WHERE name=?", (source,))[0]
    config = {**json.loads(row["config_json"] or "{}"), "sharing": {"pack": "no"}}
    region.state.execute(
        "UPDATE sources SET config_json=? WHERE name=?", (json.dumps(config), source)
    )
    kb_scope.invalidate()


def test_an_update_to_one_part_sends_that_part_only(
    region: Region,  # noqa: F811
    tmp_path: Path,
) -> None:
    kb = subscribe(region, publish(region)["result"]["digest"])
    assert kb != "launch", "a pack never takes the name of a composition"
    before = held(region, kb)
    assert len(before) == 4
    edit(region, "delivery-1", "the cutover moved to monday")
    done = publish(region)["result"]
    delta = region.state.rows("SELECT delta_digest FROM pack_releases WHERE version=2")[0]
    file = next(tmp_path.rglob(f"{delta['delta_digest']}*.pkpack"))
    seen = _inspect(region, "shared", file.read_bytes())
    assert seen["changed"] == 1 and seen["removed"] == 0, done
    update(region, kb)
    after = held(region, kb)
    changed = {path for path in after if after[path] != before[path]}
    assert changed == {"notes/delivery-1.md"}


def test_an_unavailable_part_keeps_its_last_section(region: Region) -> None:  # noqa: F811
    kb = subscribe(region, publish(region)["result"]["digest"])
    before = set(held(region, kb))
    region.state.execute(
        "UPDATE knowledge_base_lifecycle SET status='purged' WHERE kb_id='delivery'"
    )
    kb_scope.invalidate()
    edit(region, "engineering-1", "the scanner has new firmware")
    publish(region)
    update(region, kb)
    assert set(held(region, kb)) == before


def test_a_withdrawn_part_goes_with_the_next_version(region: Region) -> None:  # noqa: F811
    kb = subscribe(region, publish(region)["result"]["digest"])
    stop_sharing(region, "delivery~plans")
    result = publish(region)["result"]
    assert result["withdrawn"] == ["delivery~plans"]
    before = held(region, kb)
    update(region, kb)
    after = held(region, kb)
    assert set(after) == {"notes/engineering-1.md", "notes/engineering-2.md"}
    assert all(after[path] == before[path] for path in after)


def test_a_redaction_in_one_part_leaves_every_version(
    region: Region,  # noqa: F811
    tmp_path: Path,
) -> None:
    source = {"name": "delivery~plans", "type": "document_folder", "path": str(tmp_path / "ws")}
    region.state.execute(
        "UPDATE sources SET config_json=? WHERE name=?", (json.dumps(source), source["name"])
    )
    path = "notes/delivery-3.md"
    _doc(
        region.state,
        f"file:delivery~plans:{path}:branch=none",
        "delivery~plans",
        path,
        "walrus plan",
    )
    kb_scope.invalidate()
    kb = subscribe(region, publish(region)["result"]["digest"])
    edit(region, "delivery-1", "the cutover moved to monday")
    publish(region)
    update(region, kb)
    body = {"source": "delivery~plans", "documents": [path]}
    told = _call(region, "shared", "POST", "/knowledge-bases/delivery/redact", json=body)
    assert "launch" in told["knowledge_bases"]
    _call(region, "shared", "POST", f"/knowledge-bases/{kb}/versions", json={"action": "check"})
    for row in region.state.rows("SELECT version FROM pack_held WHERE kb_id=?", (kb,)):
        action = {"action": "rollback", "version": int(row["version"])}
        found = region.as_("shared").post(
            f"/knowledge-bases/{kb}/versions", headers=region.headers("shared"), json=action
        )
        if found.status_code == 200:
            _job(region, found.json())
        assert path not in held(region, kb)
        assert not region.state.rows(
            "SELECT 1 FROM chunks WHERE source_id LIKE ? AND text LIKE '%walrus%'", (f"{kb}~%",)
        )


def test_files_a_selection_stops_picking_wait_for_a_yes(region: Region) -> None:  # noqa: F811
    first = publish(region)["result"]["digest"]
    revision = _call(region, "shared", "GET", LAUNCH)["scope_revision"]
    dropped = {"kb": "engineering", "source": "engineering~docs", "folder": "notes"}
    body = {
        "changes": {
            "launch": {
                "type": "rules",
                "rules": [
                    {"include": True, "selector": {"type": "leaf", "kb": "engineering"}},
                    {"include": True, "selector": {"type": "leaf", "kb": "delivery"}},
                    {"include": False, "selector": _folder(dropped)},
                ],
            }
        },
        "expected": {"launch": revision},
        "idempotency_key": "narrower",
    }
    draft = _call(region, "shared", "POST", "/scope-plans", json=body)
    path = f"/scope-plans/{draft['plan_id']}/apply"
    _call(region, "shared", "POST", path, json={**body, "preview_token": draft["token"]})
    kb_scope.invalidate()
    job = publish(region, "failed")
    assert "confirm=true" in job["error"] and "engineering-1.md" in job["error"]
    assert region.state.rows("SELECT digest FROM pack_series")[0]["digest"] == first
    assert publish(region, confirm=True)["result"]["published"]["version"] == 2
