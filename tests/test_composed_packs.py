from __future__ import annotations

import io
import json
import time
from pathlib import Path
from typing import Any

import pytest

from pheasant.services import kb_scope
from tests.test_composed_kb_reads import Region, region  # noqa: F401
from tests.test_packs import _everything

pytest.importorskip("duckdb")


@pytest.fixture(autouse=True)
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PHEASANT_CREDENTIAL_KEY", "a key for these tests")


def _call(region: Region, who: str, method: str, path: str, status: int = 200, **kw: Any) -> Any:  # noqa: F811
    found = region.as_(who).request(method, path, headers=region.headers(who), **kw)
    assert found.status_code == status, found.text
    return found.json()


def _export(region: Region, who: str, kb: str, **body: Any) -> tuple[dict[str, Any], bytes]:  # noqa: F811
    started = _call(region, who, "POST", f"/knowledge-bases/{kb}/packs", json=body)
    for _ in range(200):
        job = _call(region, who, "GET", f"/jobs/{started['job_id']}")
        if job["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.1)
    assert job["status"] == "succeeded", job["error"]
    got = region.as_(who).get(job["result"]["download"], headers=region.headers(who))
    assert got.status_code == 200, got.text
    return job["result"], got.content


def _inspect(region: Region, who: str, data: bytes) -> dict[str, Any]:  # noqa: F811
    return _call(
        region,
        who,
        "POST",
        "/knowledge-bases/packs/inspect",
        files={"file": ("x.pkpack", io.BytesIO(data))},
    )


def _folder(at: dict[str, str]) -> dict[str, Any]:
    return {
        "type": "folder",
        "input": {"type": "leaf", "kb": at["kb"]},
        "source": at["source"],
        "folder": at["folder"],
    }


def _own(region: Region, source: str, owner: str) -> None:  # noqa: F811
    region.state.execute(
        "INSERT INTO source_owners(source_name, owner, assigned_by, assigned_at) VALUES(?,?,?,?) "
        "ON CONFLICT(source_name) DO UPDATE SET owner=excluded.owner",
        (source, owner, owner, "2026-01-01"),
    )


def test_a_composition_leaves_as_its_files_with_a_section_for_each_part(
    region: Region,  # noqa: F811
) -> None:
    assert region.compose("shared", "launch").status_code == 200
    told = _call(region, "shared", "POST", "/knowledge-bases/launch/packs", json={"preview": True})
    assert told["status"] == "ready", told
    result, data = _export(region, "shared", "launch")
    seen = _inspect(region, "shared", data)
    assert {s["section"] for s in seen["sources"]} == {"engineering", "delivery"}
    assert result["documents"] == seen["counts"]["documents"] == told["documents"]
    for word in (b"scope_plan", b"launch~", b"engineering~", b'"origins"', b'"expression"'):
        assert word not in data
    listed = _call(region, "shared", "GET", "/knowledge-bases/launch/packs")["packs"]
    assert [p["digest"] for p in listed] == [seen["digest"]]


def test_an_unavailable_part_is_reported_and_never_a_deletion(region: Region) -> None:  # noqa: F811
    assert region.compose("shared", "launch").status_code == 200
    before = _call(region, "shared", "GET", "/knowledge-bases/launch")
    region.state.execute(
        "UPDATE knowledge_base_lifecycle SET status='purged' WHERE kb_id='delivery'"
    )
    kb_scope.invalidate()
    told = _call(region, "shared", "POST", "/knowledge-bases/launch/packs", json={"preview": True})
    assert told["unavailable"] == ["delivery"] and told["code"] == "PACK_PARTIAL"
    after = _call(region, "shared", "GET", "/knowledge-bases/launch")
    assert before["id"] == after["id"] == "launch"
    _result, data = _export(region, "shared", "launch")
    seen = _inspect(region, "shared", data)
    assert seen["partial"] and "delivery" not in json.dumps(seen)


def test_someone_elses_part_waits_for_its_owner(region: Region) -> None:  # noqa: F811
    assert region.compose("local", "launch").status_code == 200
    source = "delivery~plans"
    _own(region, source, "dana@example.com")
    told = _call(region, "local", "POST", "/knowledge-bases/launch/packs", json={"preview": True})
    held = [e for e in told["left_out"] if e.get("source") == source]
    assert held and held[0]["code"] == "ORIGIN_NEEDS_APPROVAL"
    assert told["next"]["who"] == ["an Admin", "dana@example.com"]
    asked = _call(region, "local", "POST", "/knowledge-bases/launch/packs/requests", json={})
    assert asked["asked"] == 2
    again = _call(region, "local", "POST", "/knowledge-bases/launch/packs/requests", json={})
    assert again["asked"] == 0
    region.state.execute("UPDATE pack_approvals SET status='agreed'")
    told = _call(region, "local", "POST", "/knowledge-bases/launch/packs", json={"preview": True})
    assert not [e for e in told["left_out"] if e.get("source") == source]


def test_the_shared_key_cannot_ask_for_a_yes(region: Region) -> None:  # noqa: F811
    assert region.compose("shared", "launch").status_code == 200
    _own(region, "delivery~plans", "dana@example.com")
    path = "/knowledge-bases/launch/packs/requests"
    refused = _call(region, "shared", "POST", path, 409, json={})
    assert refused["code"] == "COMPOSITION_NEEDS_OWNER"
    assert not region.state.rows("SELECT 1 FROM pack_approvals")


def test_what_was_added_to_the_composition_leaves_encrypted_only(region: Region) -> None:  # noqa: F811
    assert region.compose("shared", "launch").status_code == 200
    client = region.as_("shared")
    headers = region.headers("shared", "launch")
    sent = client.post(
        "/sources/upload",
        headers=headers,
        files=[("files", ("notes.md", b"# Notes\n\nquokka budget", "text/markdown"))],
        data={"source_name": "uploads", "sync": "true"},
    )
    assert sent.status_code == 200, sent.text
    region.app.state.engine.sync_source("launch~uploads")
    kb_scope.invalidate()
    told = _call(region, "shared", "POST", "/knowledge-bases/launch/packs", json={"preview": True})
    assert [e["code"] for e in told["left_out"]] == ["PACK_PRIVATE"]
    _result, data = _export(region, "shared", "launch")
    assert "quokka" not in json.dumps(_inspect(region, "shared", data))
    mine = _call(region, "shared", "GET", "/knowledge-bases/packs/address")["address"]
    result, _data = _export(region, "shared", "launch", recipients=[mine])
    assert result["encrypted"] and not result["left_out"]


def test_a_task_is_saved_before_it_is_shared(region: Region) -> None:  # noqa: F811
    from pheasant.services.fluid_cut import TASK_PREFIX

    refused = _call(
        region,
        "shared",
        "POST",
        f"/knowledge-bases/{TASK_PREFIX}0123456789abcdef/packs",
        409,
        json={"preview": True},
    )
    assert refused["code"] == "TASK_NOT_SHAREABLE"


def test_the_same_document_in_two_parts_leaves_by_the_one_that_allows_it(
    region: Region,  # noqa: F811
    tmp_path: Path,
) -> None:
    sources = region.state.rows("SELECT name FROM sources ORDER BY name")
    assert {"engineering~docs", "delivery~plans"} <= {str(r["name"]) for r in sources}
    region.state.execute(
        "UPDATE artifacts SET sha256='same', relative_path='notes/same.md' "
        "WHERE id IN ('engineering-1', 'delivery-1')"
    )
    assert region.compose("shared", "launch").status_code == 200
    held = region.state.rows("SELECT config_json FROM sources WHERE name='delivery~plans'")[0]
    config = {**json.loads(held["config_json"] or "{}"), "sharing": {"pack": "no"}}
    region.state.execute(
        "UPDATE sources SET config_json=? WHERE name='delivery~plans'", (json.dumps(config),)
    )
    told = _call(region, "shared", "POST", "/knowledge-bases/launch/packs", json={"preview": True})
    assert told["documents"] == 2
    told = _call(region, "shared", "POST", "/knowledge-bases/launch/packs", json={"preview": True})
    assert {p["source"]: p["documents"] for p in told["parts"]}["engineering~docs"] == 2


def test_nothing_about_an_unselected_file_leaves(region: Region, tmp_path: Path) -> None:  # noqa: F811
    region.state.execute(
        "UPDATE artifacts SET relative_path='walrus/engineering-2.md' WHERE id='engineering-2'"
    )
    region.state.execute("UPDATE chunks SET text='walrus' WHERE artifact_id='engineering-2'")
    folder = {"kb": "engineering", "source": "engineering~docs", "folder": "walrus"}
    body = {
        "changes": {
            "narrow": {
                "type": "rules",
                "rules": [
                    {"include": True, "selector": {"type": "leaf", "kb": "engineering"}},
                    {"include": True, "selector": {"type": "leaf", "kb": "delivery"}},
                    {"include": False, "selector": _folder(folder)},
                ],
            }
        },
        "expected": {"narrow": 0},
        "idempotency_key": "narrow",
    }
    draft = _call(region, "shared", "POST", "/scope-plans", json=body)
    path = f"/scope-plans/{draft['plan_id']}/apply"
    _call(region, "shared", "POST", path, json={**body, "preview_token": draft["token"]})
    kb_scope.invalidate()
    told = _call(region, "shared", "POST", "/knowledge-bases/narrow/packs", json={"preview": True})
    assert told["documents"] == 3 and "walrus" not in json.dumps(told)
    _result, data = _export(region, "shared", "narrow")
    held = _everything(data, tmp_path)
    assert "engineeringnote1" in held and "walrus" not in held
