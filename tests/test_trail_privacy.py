# ruff: noqa: F811
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("pheasant_capture")

from tests.test_private_visibility import _config, region  # noqa: E402, F401
from tests.test_trail_api import GATEWAY, _batch, _switch_on, _wait_visible  # noqa: E402

OFF = {"extension": False, "folder": False, "agent": False}


def test_collectors_are_off_in_a_local_workspace(tmp_path: Path) -> None:
    from pheasant_capture import trail

    from pheasant.mcp_server.tools import PheasantTools
    from pheasant.security.identity import Identity, bind_identity, reset_identity

    tools = PheasantTools(_config(tmp_path, row_security=False))
    token = bind_identity(
        Identity(principal="sam@example.com", method="entra_token", roles=("Contributor",))
    )
    try:
        assert trail.get_settings(tools.services)["collectors"] == OFF
        answer = trail.ingest(tools.services, "extension", [{"url": "https://a.example/x"}])
        assert answer["stored"] == [] and answer["dropped"][0]["reason"] == "collector_off"
        assert tools.services.state.rows("SELECT COUNT(*) AS n FROM trail_events")[0]["n"] == 0
    finally:
        reset_identity(token)
        tools.engine.close()


def test_collectors_are_off_in_a_company_workspace(region: dict[str, Any]) -> None:
    for who in ("dana", "eve", "op"):
        answer = region["client"].get("/trail/settings", headers=region[who])
        assert answer.status_code == 200, answer.text
        assert answer.json()["collectors"] == OFF


def _system_count(region: dict[str, Any], sql: str, params: tuple = ()) -> int:
    from pheasant.persistence import workspace_scope

    with workspace_scope.system():
        return int(region["state"].rows(sql, params)[0]["n"])


def test_never_collect_is_dropped_before_storage(region: dict[str, Any]) -> None:
    client, dana = region["client"], region["dana"]
    _switch_on(client, dana, never_collect=["secret.example"])
    answer = _batch(
        client,
        dana,
        [
            {"url": "https://www.chase.com/statement", "text": "balance 1234"},
            {"url": "https://intranet.secret.example/plan", "text": "the plan"},
        ],
    ).json()
    assert answer["stored"] == [] and len(answer["dropped"]) == 2
    held = _system_count(
        region,
        "SELECT COUNT(*) AS n FROM trail_events WHERE url LIKE ? OR url LIKE ?",
        ("%chase.com%", "%secret.example%"),
    )
    assert held == 0
    assert _system_count(region, "SELECT COUNT(*) AS n FROM capture_items") == 0


def test_another_person_and_an_admin_read_nothing(region: dict[str, Any]) -> None:
    from pheasant.persistence import workspace_scope

    client, dana = region["client"], region["dana"]
    _switch_on(client, dana)
    _batch(client, dana, [{"url": "https://food.example/b", "text": "Banana bread loaf"}])
    assert client.get("/trail", headers=dana).json()["count"] == 1
    for who in ("eve", "op"):
        assert client.get("/trail", headers=region[who]).json()["events"] == []
        assert client.get("/trail/sessions", headers=region[who]).json()["sessions"] == []
        searched = client.post(
            "/search", json={"query": "banana bread", "include_trail": True}, headers=region[who]
        ).json()
        assert not any(h.get("type") == "trail_item" for h in searched["results"])
        forgot = client.delete("/trail", params={"all": True}, headers=region[who]).json()
        assert forgot["deleted"]["events"] == 0
    assert client.get("/trail", headers=region["token"]).status_code == 401
    assert _system_count(region, "SELECT COUNT(*) AS n FROM trail_events") == 1
    with workspace_scope.as_principal("op@host.example"):
        rows = region["state"].rows("SELECT COUNT(*) AS n FROM trail_events")
    assert int(rows[0]["n"]) == 0
    assert client.get("/trail", headers=dana).json()["count"] == 1


def test_delete_by_site_removes_chunks_and_edges_within_60_seconds(
    region: dict[str, Any],
) -> None:
    client, dana = region["client"], region["dana"]
    _switch_on(client, dana)
    made = _batch(
        client,
        dana,
        [
            {
                "url": "https://docs.example/gateway",
                "title": "Gateway credentials",
                "html": GATEWAY,
            },
            {"url": "https://food.example/c", "text": "Banana bread crumb"},
        ],
    ).json()
    kept = next(s for s in made["stored"] if s["decision"] == "kept")
    capture = client.get(f"/captures/{kept['capture_id']}", headers=dana).json()
    _wait_visible(client, dana, capture["visibility"])
    path = capture["path"]
    chunks = "SELECT COUNT(*) AS n FROM chunks c JOIN artifacts a ON a.id=c.artifact_id"
    chunks += " WHERE a.relative_path=?"
    assert _system_count(region, chunks, (path,)) > 0

    started = time.monotonic()
    forgot = client.delete("/trail", params={"site": "docs.example"}, headers=dana)
    assert forgot.status_code == 200, forgot.text
    deleted = forgot.json()["deleted"]
    assert deleted["events"] == 1 and deleted["uploads"] == 1
    assert deleted["chunks"] > 0 and deleted["vectors"] == deleted["chunks"]
    assert deleted["graph_edges"] > 0
    deadline = started + 60
    while _system_count(region, chunks, (path,)) and time.monotonic() < deadline:
        time.sleep(0.5)
    assert _system_count(region, chunks, (path,)) == 0
    assert time.monotonic() - started < 60
    left = client.get("/trail", headers=dana).json()["events"]
    assert [e["host"] for e in left] == ["food.example"]

    visit = client.delete("/trail", params={"url": "https://food.example/c"}, headers=dana)
    assert visit.json()["deleted"]["events"] == 1
    assert client.get("/trail", headers=dana).json()["events"] == []
