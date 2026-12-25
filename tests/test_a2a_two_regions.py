from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from typing import Any

import pytest
import uvicorn

from pheasant.federation import a2a_agent, arm
from pheasant.persistence import a2a_store
from pheasant.services import a2a_publish, live_sources
from tests.a2a_region import SHARED, auth, build, wait_for

pytestmark = pytest.mark.module_database


@pytest.fixture(scope="module")
def region(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    patch = pytest.MonkeyPatch()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    address = f"http://127.0.0.1:{port}"
    found = build(tmp_path_factory.mktemp("two"), patch, public_url=address)
    a2a_publish.publish(found["services"], SHARED)
    server = uvicorn.Server(
        uvicorn.Config(found["app"], host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_for(lambda: server.started)
    yield {**found, "address": address}
    server.should_exit = True
    thread.join(20)
    patch.undo()


def test_one_pheasant_asks_another_over_real_http(region, monkeypatch) -> None:
    monkeypatch.setattr(a2a_agent, "headers", lambda source: {"Authorization": "Bearer ana"})
    arm.reset_rate_limits()
    live_sources.invalidate()
    added = region["client"].post(
        "/agents",
        json={
            "name": "other",
            "address": f"{region['address']}/a2a/{SHARED}",
        },
        headers=auth("ana", None),
    )
    assert added.status_code == 200, added.text
    assert added.json()["agent"]["status"] == "trusted", added.json()["agent"]
    asked = region["client"].post(
        "/agents/other/ask",
        json={"question": "When does the zeppelin launch window open?"},
        headers=auth("ana", None),
    )
    assert asked.status_code == 200, asked.text
    assert "ninth of March" in asked.json()["answer"]
    rows, _ = a2a_store.list_tasks(region["state"], {"kb_id": SHARED}, limit=5)
    assert rows[0]["principal"] == "ana@example.com" and rows[0]["state"].endswith("COMPLETED")
