"""Harness runs appear in Activity beside syncs and exports.

The harness contributes its runs through ``Extension.activity``: a run is
``waiting`` until the runner takes it, ``running`` while it works and ``done``
with the run's own outcome, and HTTP and MCP list the same item.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.harness_support import build_region, write_tree

pytest.importorskip("pheasant_harness")

from pheasant.api.app import create_app  # noqa: E402


def test_a_harness_run_is_one_activity_item_from_waiting_to_done(tmp_path, monkeypatch):
    region = build_region(tmp_path, monkeypatch)
    docs = write_tree(
        region.workspace / "docs",
        {"refunds.md": "# Refunds\n\nRefunds above 500 USD need manager approval.\n"},
    )
    with TestClient(create_app(region.config)) as http:
        reg = http.post("/harness/registrations", json={"uri": f"file://{docs}"}).json()["id"]
        request = {
            "workload": "answer",
            "question": "Who approves large refunds?",
            "inputs": [reg],
            "identifiers": ["manager approval"],
            "discovery": "off",
        }
        run_id = http.post("/harness/runs", json={"request": request, "client_key": "a1"}).json()[
            "run_id"
        ]

        def item() -> dict:
            listing = http.get("/activity").json()
            assert listing["unavailable"] == []
            return next(entry for entry in listing["items"] if entry["id"] == f"harness:{run_id}")

        waiting = item()
        assert waiting["kind"] == "harness:run"
        assert (waiting["state"], waiting["active"]) == ("waiting", True)
        assert waiting["label"] == "Harness: Who approves large refunds?"
        assert waiting["link"] == f"/harness?run={run_id}"
        assert waiting["origin"] == "harness"

        for _ in range(10):
            if http.post(f"/harness/runs/{run_id}/step").json()["state"] == "succeeded":
                break
        done = item()
        assert (done["state"], done["outcome"], done["active"]) == ("done", "succeeded", False)

    via_mcp = region.tools.list_activity(region.config.knowledge_base_id)
    assert any(
        entry["id"] == f"harness:{run_id}" and entry["outcome"] == "succeeded"
        for entry in via_mcp["items"]
    )


def test_an_extension_that_fails_is_named_and_never_fails_the_list(tmp_path, monkeypatch):
    from dataclasses import replace

    from pheasant import extensions
    from pheasant.services import activity

    region = build_region(tmp_path, monkeypatch)
    broken = [
        replace(extension, activity=lambda *_: (_ for _ in ()).throw(RuntimeError("down")))
        if extension.id == "harness"
        else extension
        for extension in extensions.installed_extensions()
    ]
    monkeypatch.setattr(extensions, "installed_extensions", lambda: tuple(broken))

    listing = region.tools.list_activity(region.config.knowledge_base_id)
    assert listing["unavailable"] == ["harness"]
    assert activity.from_extension("harness", {"id": "x", "state": "sleeping"}) is None


def test_clear_harness_activity_keeps_runs_and_is_private_to_the_viewer(tmp_path, monkeypatch):
    from pheasant.security.identity import Identity, bind_identity, reset_identity
    from pheasant.services.activity import clear_extension_activity

    region = build_region(tmp_path, monkeypatch)
    docs = write_tree(region.workspace / "docs", {"note.md": "# Note\n\nA short source."})
    with TestClient(create_app(region.config)) as http:
        reg = http.post("/harness/registrations", json={"uri": f"file://{docs}"}).json()["id"]
        request = {"workload": "answer", "question": "What is in the note?", "inputs": [reg]}

        def start(key: str) -> str:
            return http.post("/harness/runs", json={"request": request, "client_key": key}).json()[
                "run_id"
            ]

        def finish(run_id: str) -> None:
            assert http.post(f"/harness/runs/{run_id}/cancel").is_success
            for _ in range(10):
                if http.post(f"/harness/runs/{run_id}/step").json()["state"] == "cancelled":
                    return
            pytest.fail(f"run {run_id} did not finish cancellation")

        def activity() -> dict[str, dict]:
            return {
                item["id"]: item
                for item in http.get("/activity").json()["items"]
                if item["extension"] == "harness"
            }

        kept = start("active")
        first = start("clear-one")
        later = start("clear-all")
        finish(first)
        finish(later)
        first_item, later_item, active_item = (f"harness:{run}" for run in (first, later, kept))
        before = activity()
        assert before[first_item]["clearable"]
        assert not before[active_item].get("clearable")
        assert (
            http.delete("/activity/extensions", params={"item_id": active_item}).status_code == 404
        )
        other = Identity(principal="user:other", method="token", roles=("Reader",))
        token = bind_identity(other)
        try:
            with pytest.raises(ValueError, match="No finished harness activity"):
                clear_extension_activity(region.services, item_id=first_item)
        finally:
            reset_identity(token)

        response = http.delete("/activity/extensions", params={"item_id": first_item})
        assert response.status_code == 200 and response.json() == {"cleared": 1}
        assert http.delete("/activity/extensions", params={"item_id": first_item}).json() == {
            "cleared": 0
        }
        assert set(activity()) == {later_item, active_item}
        assert http.delete("/activity/extensions").json() == {"cleared": 1}
        assert set(activity()) == {active_item}
        assert {run["run_id"] for run in http.get("/harness/runs").json()["runs"]} == {
            first,
            later,
            kept,
        }
        assert http.get(f"/harness/runs/{first}/events").json()["events"]

    other_operator = Identity(principal="user:operator", method="token", roles=("Admin",))
    token = bind_identity(other_operator)
    try:
        listing = region.tools.list_activity(region.config.knowledge_base_id)
    finally:
        reset_identity(token)
    assert {item["id"] for item in listing["items"] if item["extension"] == "harness"} == {
        first_item,
        later_item,
        active_item,
    }
