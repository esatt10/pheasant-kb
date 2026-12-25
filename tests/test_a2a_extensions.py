from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pheasant_gtm")
pytest.importorskip("pheasant_capture")
pytest.importorskip("pheasant_workplace")

from fastapi.testclient import TestClient  # noqa: E402

from pheasant.a2a import protocol as p  # noqa: E402
from pheasant.api.app import create_app  # noqa: E402
from pheasant.services import a2a_publish  # noqa: E402
from tests import test_gtm_native_descriptions, test_workplace  # noqa: E402
from tests.a2a_region import message  # noqa: E402

gtm_region = pytest.fixture(name="gtm_region")(
    test_gtm_native_descriptions.region.__wrapped__
    if hasattr(test_gtm_native_descriptions.region, "__wrapped__")
    else test_gtm_native_descriptions.region
)
slack_api = test_workplace.slack_api


def ask(client: TestClient, kb: str, question: str) -> dict[str, Any]:
    answer = client.post(
        f"/a2a/{kb}/v1/message:send",
        json={"message": message(question)},
        headers={"A2A-Version": "1.0"},
    )
    assert answer.status_code == 200, answer.text
    task = answer.json()["task"]
    assert task["status"]["state"] == p.COMPLETED, task["status"]
    return task


def cited(task: dict[str, Any]) -> list[dict[str, Any]]:
    return [part["data"] for part in task["artifacts"][0]["parts"] if "data" in part]


def test_a_gtm_catalogs_company_is_answered_over_a2a(gtm_region) -> None:
    tools, client, _, _ = gtm_region
    tools.engine.sync_source("native-test", "incremental")
    kb = tools.config.knowledge_base_id
    a2a_publish.publish(tools.services, kb)
    task = ask(client, kb, "What does Acme build for warehouse barcode scanning?")
    assert any(data["source"] == "native-test" for data in cited(task))
    assert "barcode scanning" in json.dumps(task["artifacts"])


def test_a_captured_page_is_answered_over_a2a(tmp_path: Path) -> None:
    from pheasant_capture import service

    config, tools = test_workplace._region(tmp_path)
    page = "# Egret count\n\nThe egret count on the salt marsh rose to forty in May.\n"
    service.add_page(tools.services, "https://birds.example/egret", page, title="Egret count")
    for row in tools.list_sources(config.knowledge_base_id)["sources"]:
        tools.engine.sync_source(row["name"], "incremental")
    kb = config.knowledge_base_id
    a2a_publish.publish(tools.services, kb)
    task = ask(TestClient(create_app(config)), kb, "How high did the egret count rise?")
    assert "forty in May" in json.dumps(task["artifacts"]) and cited(task)


def test_a_saved_slack_thread_is_answered_over_a2a(tmp_path, slack_api, monkeypatch) -> None:
    from pheasant_workplace import conversation, service, slack, store

    import pheasant.services.attachments as attachments

    config, tools = test_workplace._region(tmp_path)
    service.bind_channel(tools.services, "slack", "C1", sources=[], save_source="threads")
    monkeypatch.setattr(attachments, "archive_start", lambda context, source: {"status": "queued"})
    link = store.Link(
        "slack", "T1", "U1", "local", {"roles": ["Admin"]}, "Pat", "local", store.now_iso()
    )
    store.put_link(tools.services, link)
    incoming = conversation.Incoming("slack", "T1", "C1", "U1", "save", "100.1")
    conversation.handle(tools.services, incoming, slack.Outlet("C1", "100.1", "U1"))
    tools.engine.sync_source("threads", "incremental")
    kb = config.knowledge_base_id
    a2a_publish.publish(tools.services, kb)
    task = ask(TestClient(create_app(config)), kb, "What was said about within 30 days?")
    assert any(data["source"] == "threads" for data in cited(task))
    assert "30 days" in json.dumps(task["artifacts"])
