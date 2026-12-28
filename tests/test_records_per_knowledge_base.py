from __future__ import annotations

from typing import Any

import pytest

from pheasant.artifacts.steering import for_sources
from pheasant.search.criteria import source_of
from tests.test_pooled_knowledge_bases import HEADER, KB, launched, region  # noqa: F401

pytestmark = pytest.mark.module_database

SOURCE = f"{KB}~artifact-records"


def _record(client: Any, text: str, headers: dict[str, str], **body: Any) -> dict[str, Any]:
    response = client.post(
        "/artifacts/records", json={"text": text, "scope": "org", **body}, headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def _ids(client: Any, headers: dict[str, str]) -> set[str]:
    return {
        r["record_id"] for r in client.get("/artifacts/records", headers=headers).json()["records"]
    }


def test_a_record_belongs_to_the_knowledge_base_it_was_written_in(region, launched):  # noqa: F811
    client = region["client"]
    pooled = _record(client, "The zeppelin hangar key is brass.", {HEADER: KB}, scope="user")
    home = _record(
        client, "The vault key is steel.", {}, scope="user", knowledge_base=region["configured"]
    )
    assert pooled["source"] == SOURCE
    assert home["source"] == "artifact-records"
    assert _ids(client, {HEADER: KB}) == {pooled["artifact_id"]}
    assert home["artifact_id"] in _ids(client, {})
    assert pooled["artifact_id"] not in _ids(client, {})

    def found(query: str, headers: dict[str, str]) -> set[str]:
        hits = client.post(
            "/search", json={"query": query, "mode": "text", "max_results": 20}, headers=headers
        ).json()["results"]
        return {source_of(hit) for hit in hits}

    assert SOURCE in found("zeppelin hangar key brass", {HEADER: KB})
    assert SOURCE not in found("zeppelin hangar key brass", {})


def test_a_ranking_rule_stays_in_its_knowledge_base():
    records = [
        {"record_id": "home", "source_id": "artifact-records"},
        {"record_id": "pooled", "source_id": SOURCE},
    ]
    assert [r["record_id"] for r in for_sources(records, [])] == ["home"]
    assert [r["record_id"] for r in for_sources(records, ["docs"])] == ["home"]
    assert [r["record_id"] for r in for_sources(records, [f"{KB}~notes"])] == ["pooled"]
    assert for_sources(records, ["docs", f"{KB}~notes"]) == []


def test_api_2_a_record_without_a_knowledge_base_is_refused_once_more_than_one_exists(
    region,  # noqa: F811
    launched,  # noqa: F811
):
    refused = region["client"].post("/artifacts/records", json={"text": "Which base?"})
    assert refused.status_code == 422
    assert refused.json()["code"] == "KNOWLEDGE_BASE_REQUIRED"
