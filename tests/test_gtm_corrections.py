# ruff: noqa: E402

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

pytest.importorskip("pheasant_gtm")

from pheasant_gtm import catalog_store

from tests.test_gtm_field_overrides import PAGE, PREFIX, SOURCE, _region

COMPANY = PREFIX + "/companies/acme"


@pytest.fixture
def catalog(monkeypatch, loaded_config):
    tools, client, _ = _region(monkeypatch, loaded_config, {"page": PAGE})
    try:
        tools.engine.sync_source(SOURCE, "incremental")
        yield tools, client
    finally:
        client.__exit__(None, None, None)


def _employees(client: Any) -> dict[str, Any]:
    return client.get(COMPANY).json()["fields"]["employees"]


def _previous(answer: str) -> dict[str, Any]:
    page = {"source": SOURCE, "path": "acme/company-context.md"}
    return {"question": "How big is Acme?", "answer": answer, "documents": [page]}


def test_a_wrong_figure_said_in_chat_changes_the_company_and_can_be_undone(catalog):
    tools, client = catalog
    assert _employees(client)["value"] == 1200
    before = (datetime.now(UTC) - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    said = {
        "text": "That's wrong, the number of employees is 900",
        "answer": False,
        "previous": _previous("Acme has approximately 1,200 employees [1]."),
    }
    [card] = client.post("/agent/talk", json=said).json()["parts"]
    [subject] = card["subjects"]
    assert (subject["extension"], subject["name"]) == ("gtm", "Acme")
    assert card["suggested"] == {"subject": 0, "field": "employees", "value": "900"}
    assert _employees(client)["value"] == 1200

    target = {key: subject[key] for key in ("extension", "source", "id")}
    sent = {
        "correct": "900",
        "question": card["question"],
        "target": {**target, "field": "employees"},
    }
    refused = client.post("/corrections", json={**sent, "correct": "many"})
    assert refused.status_code == 422 and client.get("/corrections").json()["total"] == 0
    reply = client.post("/corrections", json=sent)
    assert reply.status_code == 200, reply.text
    made = reply.json()["correction"]
    assert (made["wrong"], made["correct"], made["state"]) == ("1200", "900", "active")

    found = client.post("/search", json={"query": "How many employees does Acme have?"}).json()
    assert found["corrections"][0]["label"] == "Acme, employees"
    tools.engine.sync_source(SOURCE, "incremental")
    employees = _employees(client)
    assert (employees["status"], employees["value"]) == ("manual", 900)
    assert "Employees (set manually): 900" in client.get(COMPANY).json()["markdown"]

    past = client.get("/corrections", params={"as_of": before}).json()
    assert past["total"] == 0
    undone = client.post(f"/corrections/{made['id']}/undo", json={})
    assert undone.status_code == 200, undone.text
    tools.engine.sync_source(SOURCE, "incremental")
    assert _employees(client)["value"] == 1200


def test_undoing_brings_back_the_value_a_person_had_set_before(catalog):
    tools, client = catalog
    client.put(COMPANY + "/fields/employees", json={"value": 1000, "note": "By phone"})
    target = {"extension": "gtm", "source": SOURCE, "id": "acme", "field": "employees"}
    made = client.post("/corrections", json={"correct": "900", "target": target}).json()
    assert made["correction"]["state"] == "active"
    undone = client.post(f"/corrections/{made['correction']['id']}/undo", json={})
    assert undone.status_code == 200, undone.text
    held = catalog_store.overrides(tools.engine.state, SOURCE, "acme")["employees"]
    assert (held["value"], held["note"]) == (1000, "By phone")


def test_a_company_is_corrected_by_name_without_an_earlier_answer(catalog):
    _, client = catalog
    said = {"text": "Change the city of Acme to Indianapolis", "answer": False}
    [card] = client.post("/agent/talk", json=said).json()["parts"]
    assert card["suggested"] == {"subject": 0, "field": "city", "value": "Indianapolis"}
    said["text"] = "Change the font of the page to blue"
    assert client.post("/agent/talk", json=said).json()["intent"] == "question"
