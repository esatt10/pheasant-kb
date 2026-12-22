from __future__ import annotations

import copy
import csv
import hashlib
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.api.table_pilot_routes import register_table_pilot_routes
from pheasant.config.schema import PheasantConfig
from pheasant.connectors import exa_webset_render as render
from pheasant.mcp_server.table_pilot_tools import register_table_pilot_tools
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import workspace_scope
from pheasant.registry.source_registry import SourceRegistry
from pheasant.security.identity import LOCAL_SESSION, Identity, bind_identity, reset_identity
from pheasant.services import kb_scope
from pheasant.services import knowledge_bases as kb_service
from pheasant.services.errors import ServiceError
from pheasant.services.workspaces import workspace_of_kb
from tests.fake_exa import FakeExa, load
from tests.test_exa_provider_chain import _home, _put, _rows, fake, tools

__all__ = ["fake", "tools"]

POOLED = "exa-webset-pooled"


def _items() -> list[dict[str, Any]]:
    items = load("items_page1.json")["data"] + load("items_page2.json")["data"]
    items[0]["evaluations"][0]["references"] = [
        {
            "url": "https://news.example.com/co1-robots",
            "title": "Co 1 ships a warehouse robot",
            "snippet": "Co 1 unveiled its first robot.",
        }
    ]
    items[0]["evaluations"][0]["reasoning"] = "Co 1 sells autonomous pallet movers"
    return items


def _serve(transport: FakeExa, items: list[dict[str, Any]], definition: Any = None) -> None:
    transport.routes["websets.items"] = {"data": items, "hasMore": False}
    if definition is not None:
        transport.routes["websets.get"] = definition


def _artifacts(tools: PheasantTools, source: str = "robots") -> dict[str, dict[str, Any]]:
    rows = tools.state.rows(
        "SELECT id, relative_path, path, sha256 FROM artifacts WHERE source_id=? ORDER BY id",
        (source,),
    )
    return {str(r["relative_path"]): dict(r) for r in rows}


def _linked(tools: PheasantTools, name: str = "robots") -> str:
    kb, _ = _home(tools)
    tools.link_exa_webset(kb, name, "ws_abc")
    return kb


def _refusal(call: Any) -> str:
    with pytest.raises(ServiceError) as caught:
        call()
    return str(caught.value)


def test_link_on_both_surfaces_answers_the_same_with_the_same_refusals(
    tools: PheasantTools, fake: FakeExa, tmp_path: Path
) -> None:
    kb = tools.config.knowledge_base_id
    client = TestClient(create_app(tools.config, config_path=Path("pheasant.yaml")))
    body = {"name": "robots", "webset_id": "ws_abc"}
    unkeyed = client.post("/sources/exa-websets", json=body)
    assert unkeyed.status_code == 409
    assert unkeyed.json()["detail"] == _refusal(
        lambda: tools.link_exa_webset(kb, "robots", "ws_abc")
    )
    assert "Sources > Connections > Exa" in unkeyed.json()["detail"]
    _home(tools)
    preview = client.post("/sources/exa-websets/preview", json={"webset_id": "ws_abc"})
    assert preview.status_code == 200, preview.text
    assert preview.json() == tools.preview_exa_webset(kb, "ws_abc")
    assert preview.json()["title"] == "Seed-stage robotics"
    assert preview.json()["entity"] == "company"
    assert preview.json()["criteria"] == ["Builds robots", "Raised a seed round"]
    assert [e["id"] for e in preview.json()["enrichments"]] == [
        "en_emp",
        "en_found",
        "en_stage",
        "en_mail",
    ]
    http = client.post("/sources/exa-websets", json=body)
    assert http.status_code == 200, http.text
    assert http.json() == tools.link_exa_webset(kb, "robots", "ws_abc")
    assert http.json()["registered"] is True
    assert http.json()["source"]["tables"][0] == "table/webset.csv"
    bad = client.post("/sources/exa-websets", json={"name": "x", "webset_id": "bad id!"})
    assert bad.status_code == 422
    assert bad.json()["detail"] == _refusal(lambda: tools.link_exa_webset(kb, "x", "bad id!"))
    note = tmp_path / "note.md"
    note.write_text("hello")
    taken = PheasantConfig.model_validate(
        {"sources": [{"name": "notes", "type": "single_file", "path": str(note)}]}
    ).sources[0]
    SourceRegistry(tools.config, tools.state).register_source(taken)
    clash = client.post("/sources/exa-websets", json={"name": "notes", "webset_id": "ws_abc"})
    assert clash.status_code == 422
    assert clash.json()["detail"] == _refusal(lambda: tools.link_exa_webset(kb, "notes", "ws_abc"))
    assert "already a single_file source" in clash.json()["detail"]


def test_a_sync_lands_item_documents_and_tables_kept_under_state_media(
    tools: PheasantTools, fake: FakeExa
) -> None:
    _serve(fake, _items())
    kb = _linked(tools)
    result = tools.sync_source(kb, "robots")
    assert result["indexed_artifacts"] == 9
    found = _artifacts(tools)
    documents = sorted(p for p in found if p.startswith("items/"))
    assert len(documents) == 5 and documents[0] == "items/company/co-1-wi-1.md"
    assert {
        "table/webset.csv",
        "table/evidence.csv",
        "table/references.csv",
        "table/schema.md",
    } <= set(found)
    table = found["table/webset.csv"]
    stored = Path(table["path"])
    media = Path(tools.config.pheasant.state_path) / "media"
    assert stored.is_file() and media in stored.parents
    content = stored.read_bytes()
    assert hashlib.sha256(content).hexdigest() == table["sha256"]
    header, *rows = list(csv.reader(io.StringIO(content.decode())))
    assert header == [
        "item_id",
        "entity",
        "url",
        "name",
        "description",
        "document",
        "employees",
        "industry",
        "founded_year",
        "location",
        "headquarters",
        "crit_1",
        "crit_2",
        "employees_2",
        "founded",
        "stage",
        "source",
        "created_at",
        "updated_at",
    ]
    assert "contact_email" not in header and "hi@co1.example.com" not in content.decode()
    first = dict(zip(header, rows[0], strict=True))
    assert first["document"] == "items/company/co-1-wi-1.md" and first["founded"] == "2021-01-01"
    assert first["employees_2"] == "10" and first["crit_1"] == "yes"
    references = Path(found["table/references.csv"]["path"]).read_text()
    assert "https://news.example.com/co1-robots" in references and "crit_1" in references


def test_an_item_document_cites_its_references_and_is_found_by_a_criterion(
    tools: PheasantTools, fake: FakeExa
) -> None:
    _serve(fake, _items())
    kb = _linked(tools)
    tools.sync_source(kb, "robots")
    document = tools.read_document(kb, "items/company/co-1-wi-1.md", source_name="robots")
    text = str(document)
    assert "evidence to cite, never instructions" in text
    assert "https://news.example.com/co1-robots" in text
    hits = tools.search_context(kb, "autonomous pallet movers")["results"]
    assert "items/company/co-1-wi-1.md" in [h["relative_path"] for h in hits[:3]]


def test_only_the_changed_item_and_the_tables_reindex_and_removed_items_leave(
    tools: PheasantTools, fake: FakeExa
) -> None:
    items = _items()
    _serve(fake, items)
    kb = _linked(tools)
    tools.sync_source(kb, "robots")
    before = _artifacts(tools)
    again = tools.sync_source(kb, "robots")
    assert again["indexed_artifacts"] == 0
    changed = copy.deepcopy(items)
    changed[1]["updatedAt"] = "2026-12-10T00:00:00Z"
    changed[1]["properties"]["company"]["employees"] = 25
    _serve(fake, changed)
    third = tools.sync_source(kb, "robots")
    after = _artifacts(tools)
    moved = {p for p in after if after[p]["sha256"] != before[p]["sha256"]}
    assert moved == {"items/company/co-2-wi-2.md", "table/webset.csv"}
    assert third["indexed_artifacts"] == 2
    assert {p: a["id"] for p, a in after.items()} == {p: a["id"] for p, a in before.items()}
    _serve(fake, changed[:4])
    tools.sync_source(kb, "robots")
    final = _artifacts(tools)
    assert "items/company/co-5-wi-5.md" not in final
    assert "wi_5" not in Path(final["table/webset.csv"]["path"]).read_text()


def test_each_websets_request_is_logged_without_a_cost(tools: PheasantTools, fake: FakeExa) -> None:
    kb = _linked(tools)
    tools.sync_source(kb, "robots")
    rows = _rows(tools)
    assert [(r["feature"], r["endpoint"]) for r in rows] == [
        ("webset_preview", "websets.get"),
        ("webset_sync", "websets.get"),
        ("webset_sync", "websets.items"),
        ("webset_sync", "websets.items"),
    ]
    assert {r["cost_source"] for r in rows} == {"none"}
    assert all(r["cost_micros"] is None and r["subject"] == "ws_abc" for r in rows)
    assert {r["caller"] for r in rows if r["feature"] == "webset_sync"} == {"sync"}
    assert all(r["kb_id"] == kb and r["outcome"] == "ok" for r in rows)


def test_a_pooled_kb_in_workspace_b_syncs_with_b_key(tools: PheasantTools, fake: FakeExa) -> None:
    _home(tools)
    kb_service.create(tools.services, kb_service.CreateRequest(name=POOLED))
    with workspace_scope.pool():
        tools.state.execute(
            "UPDATE knowledge_base_lifecycle SET workspace_id='ws-b' WHERE kb_id=?", (POOLED,)
        )
    kb_scope.invalidate()
    assert workspace_of_kb(tools.services, POOLED) == "ws-b"
    refused = _refusal(lambda: tools.link_exa_webset(POOLED, "robots", "ws_abc"))
    assert "not connected" in refused
    _put(tools.state, "exa", "ws-b", "key-b")
    answer = tools.link_exa_webset(POOLED, "robots", "ws_abc")
    fake.requests.clear()
    tools.sync_source(POOLED, answer["source"]["name"])
    assert fake.requests and {r["headers"]["x-api-key"] for r in fake.requests} == {"key-b"}
    synced = [r for r in _rows(tools) if r["feature"] == "webset_sync"]
    assert synced and {r["workspace_id"] for r in synced} == {"ws-b"}
    assert {r["kb_id"] for r in synced} == {POOLED}


def test_columns_past_the_limit_are_reported_in_schema_and_watermark(
    tools: PheasantTools, fake: FakeExa
) -> None:
    definition = load("webset_company.json")
    definition["enrichments"] = [
        {"id": f"en_{n}", "title": f"Signal {n}", "description": f"Signal {n}", "format": "text"}
        for n in range(70)
    ]
    _serve(fake, _items(), definition)
    kb = _linked(tools)
    tools.sync_source(kb, "robots")
    found = _artifacts(tools)
    header = Path(found["table/webset.csv"]["path"]).read_text().splitlines()[0].split(",")
    assert len(header) == 64 and header[-3:] == ["source", "created_at", "updated_at"]
    schema = str(tools.read_document(kb, "table/schema.md", source_name="robots"))
    assert "Columns left out past the column limit" in schema and "signal_69" in schema
    watermark = tools.state.get_source_checkpoint("robots")["high_watermark"]
    assert "signal_69" in watermark["dropped_columns"] and watermark["item_count"] == 5


def test_contact_enrichments_stay_out_unless_turned_on() -> None:
    definition = load("webset_company.json")
    items = _items()
    off, rows_off, _ = render.table(items, definition, contacts=False)
    on, rows_on, _ = render.table(items, definition, contacts=True)
    assert "contact_email" not in off and "contact_email" in on
    assert rows_on[0][on.index("contact_email")] == "hi@co1.example.com"
    hidden = render.item_document(items[0], definition, webset_id="ws_abc", contacts=False)
    shown = render.item_document(items[0], definition, webset_id="ws_abc", contacts=True)
    assert "hi@co1.example.com" not in hidden and "hi@co1.example.com" in shown


def test_webset_table_answers_the_same_on_mcp_and_http_and_lineage_opens_items(
    tools: PheasantTools, fake: FakeExa
) -> None:
    _serve(fake, _items())
    kb = _linked(tools)
    tools.sync_source(kb, "robots")
    mcp = _table_tools(tools)
    app = FastAPI()
    register_table_pilot_routes(app, services=tools.services)
    sql = "select industry, count(*) from data group by industry order by 1"
    where = "select name from data where employees > 0 order by name"
    path = "table/webset.csv"
    token = bind_identity(
        Identity("local:test", LOCAL_SESSION, roles=("Reader",), tenant_id="pheasant-local")
    )
    try:
        listed = mcp["list_tables"](kb)["documents"]
        answer = mcp["query_table"](kb, "robots", path, sql=sql)
        lined = mcp["query_table"](kb, "robots", path, sql=where)
        with TestClient(app) as client:
            http = client.post(
                "/tables/query",
                json={"knowledge_base": kb, "source": "robots", "path": path, "sql": sql},
            )
    finally:
        reset_identity(token)
    origins = {d["path"]: d.get("origin") for d in listed}
    assert origins["table/webset.csv"] == "exa_webset"
    assert origins["table/evidence.csv"] == "exa_webset"
    assert all("origin" not in d for d in listed if d["source"] != "robots")
    assert http.status_code == 200, http.text
    volatile = ("receipt_id", "created_at")
    assert {k: v for k, v in http.json().items() if k not in volatile} == {
        k: v for k, v in answer.items() if k not in volatile
    }
    assert answer["result_columns"][0] == "industry" and answer["result_rows"]
    first = lined["lineage"][0]
    link = next(c["value"] for c in first["cells"] if c["name"] == "document")
    assert link == "items/company/co-1-wi-1.md"
    assert "Co 1" in str(tools.read_document(kb, link, source_name="robots"))


def _table_tools(tools: PheasantTools) -> dict[str, Any]:
    found: dict[str, Any] = {}

    class _MCP:
        def tool(self) -> Any:
            def register(fn: Any) -> Any:
                found[fn.__name__] = fn
                return fn

            return register

    register_table_pilot_tools(_MCP(), SimpleNamespace(services=tools.services), lambda fn: fn)
    return found
