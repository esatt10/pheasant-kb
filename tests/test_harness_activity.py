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
