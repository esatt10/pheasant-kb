from __future__ import annotations

import io
import json
import zipfile
from typing import Any

import pytest

from pheasant.graph import entity_registry
from pheasant.graph.provenance import REFERS_TO
from pheasant.services import kb_scope
from tests.test_composed_kb_reads import Region, region  # noqa: F401


def _narrow(region: Region) -> dict[str, Any]:  # noqa: F811
    client = region.as_("shared")
    headers = region.headers("shared")
    one = {"id": "engineering-1", "source": "engineering~docs", "path": "notes/engineering-1.md"}
    body = {
        "changes": {
            "narrow": {
                "type": "union",
                "items": [
                    {
                        "type": "files",
                        "input": {"type": "leaf", "kb": "engineering"},
                        "files": [one],
                    },
                    {"type": "leaf", "kb": "delivery"},
                ],
            }
        },
        "expected": {"narrow": 0},
        "idempotency_key": "narrow",
    }
    draft = client.post("/scope-plans", headers=headers, json=body)
    assert draft.status_code == 200, draft.text
    applied = client.post(
        f"/scope-plans/{draft.json()['plan_id']}/apply",
        headers=headers,
        json={**body, "preview_token": draft.json()["token"]},
    )
    assert applied.status_code == 200, applied.text
    kb_scope.invalidate()
    return region.headers("shared", "narrow")


def _mentions(region: Region) -> None:  # noqa: F811
    graph = region.app.state.engine.graph_builder.graph
    key = entity_registry.canonical_id(
        region.app.state.engine.config.knowledge_base_id,
        entity_registry.resolve("Acme Kiln").key,
    )
    graph.add_node(key, type=entity_registry.CANONICAL_TYPE, label="Acme Kiln")
    for number, document in ((1, "engineering-1"), (2, "engineering-2"), (3, "delivery-1")):
        mention = f"entity:{number}:acme-kiln"
        graph.add_node(document, type="file", label=document)
        graph.add_node(mention, type=entity_registry.MENTION_TYPE, label="Acme Kiln")
        graph.add_edge(document, mention, type="mentions")
        graph.add_edge(mention, key, type=REFERS_TO)


def test_every_read_uses_the_same_files(region: Region) -> None:  # noqa: F811
    pytest.importorskip("duckdb")
    headers = _narrow(region)
    client = region.as_("shared")
    listed = client.get("/documents", headers=headers).json()["documents"]
    paths = {d["path"] for d in listed if d["source"] == "engineering~docs"}
    assert paths == {"notes/engineering-1.md"}
    got = client.get("/sources/engineering~docs/export?format=zip&download=true", headers=headers)
    assert got.status_code == 200, got.text
    names = zipfile.ZipFile(io.BytesIO(got.content)).namelist()
    assert any("engineering-1" in n for n in names) and not any("engineering-2" in n for n in names)
    told = client.get("/sources/engineering~docs/overview", headers=headers)
    assert told.status_code == 200, told.text
    assert told.json()["guide"]["documents"] == 1
    for way in ("node-link-json", "cytoscape-json"):
        graph = client.get(f"/graph/export/{way}", headers=headers)
        assert graph.status_code == 200, graph.text
        assert "engineering-2" not in json.dumps(graph.json())
    preview = client.post("/knowledge-bases/narrow/packs", headers=headers, json={"preview": True})
    assert preview.status_code == 200, preview.text
    assert preview.json()["documents"] == len(listed) == 3


def test_an_entity_card_counts_only_the_selected_files(region: Region) -> None:  # noqa: F811
    headers = _narrow(region)
    _mentions(region)
    found = region.as_("shared").get("/entities", headers=headers, params={"name": "Acme Kiln"})
    assert found.status_code == 200, found.text
    assert {d["path"] for d in found.json()["documents"]["items"]} == {
        "notes/engineering-1.md",
        "notes/delivery-1.md",
    }


def test_a_table_is_read_through_the_composition(region: Region) -> None:  # noqa: F811
    headers = _narrow(region)
    client = region.as_("shared")
    outside = client.post(
        "/tables/describe",
        headers=headers,
        json={"knowledge_base": "narrow", "source": "archive~old", "path": "notes/archive-1.md"},
    )
    assert outside.status_code in (400, 404), outside.text
    inside = client.post(
        "/tables/describe",
        headers=headers,
        json={
            "knowledge_base": "narrow",
            "source": "engineering~docs",
            "path": "notes/engineering-1.md",
        },
    )
    assert inside.status_code == 400 and "format" in inside.text
