from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import time_travel
from pheasant.services.errors import ServiceError
from pheasant.sync import engine

BEFORE = "2026-02-01T00:00:00Z"
FIRST = "2026-03-01T00:00:00Z"
BETWEEN = "2026-04-01T00:00:00Z"
SECOND = "2026-05-01T00:00:00Z"
AFTER = "2026-06-01T00:00:00Z"

OLD = "# Pricing\n\nThe enterprise plan costs forty dollars per seat.\n"
NEW = "# Pricing\n\nThe enterprise plan costs ninety dollars per seat.\n"


class Region:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, **storage: Any) -> None:
        self.root = root
        self.workspace = root / "workspace"
        self.workspace.mkdir()
        self.instant = FIRST
        monkeypatch.setattr(time_travel, "now", lambda: self.instant)
        monkeypatch.setattr(engine, "utc_now", lambda: self.instant)
        self.config = PheasantConfig.model_validate(
            {
                "pheasant": {
                    "name": "travel",
                    "state_path": str(root / "state"),
                    "workspace_root": str(self.workspace),
                    "exports_path": str(root / "exports"),
                    "defaults": "standalone",
                },
                "server": {"host": "127.0.0.1"},
                "storage": {"graph_snapshots": False, **storage},
                "sources": [
                    {
                        "name": "docs",
                        "type": "markdown_folder",
                        "path": str(self.workspace),
                        "include": ["**/*.md"],
                    }
                ],
            }
        )
        self.tools = PheasantTools(self.config)
        self.kb = self.config.knowledge_base_id

    def write(self, path: str, text: str) -> None:
        (self.workspace / path).write_text(text, encoding="utf-8")

    def sync(self, at: str, mode: str = "incremental") -> None:
        self.instant = at
        self.tools.engine.sync_source("docs", mode)
        self.tools.engine.reload_graph()

    def client(self) -> TestClient:
        return TestClient(create_app(self.config, config_path=str(self.root / "pheasant.yaml")))


@pytest.fixture()
def region(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Region:
    built = Region(tmp_path, monkeypatch, history={"keep_days": None})
    built.write("pricing.md", OLD)
    built.write("legacy.md", "# Legacy\n\nThe heron adapter is supported.\n")
    built.write("stable.md", "# Stable\n\nThe otter bridge never changes.\n")
    built.sync(FIRST, "full")
    built.write("pricing.md", NEW)
    (built.workspace / "legacy.md").unlink()
    built.sync(SECOND)
    built.instant = AFTER
    return built


def _texts(payload: dict[str, Any]) -> str:
    return str([row.get("preview") or row for row in payload["results"]])


def _paths(payload: dict[str, Any]) -> set[str]:
    return {str(row.get("relative_path")) for row in payload["results"]}


def test_a_search_is_the_latest_by_default_and_the_past_when_asked(region: Region) -> None:
    now = region.tools.search_context(region.kb, "enterprise plan seat", "hybrid", 5)
    then = region.tools.search_context(
        region.kb, "enterprise plan seat", "hybrid", 5, as_of=BETWEEN
    )
    assert "ninety" in _texts(now) and "forty" not in _texts(now)
    assert "forty" in _texts(then) and "ninety" not in _texts(then)
    assert "as_of" not in now
    assert then["as_of"]["instant"] == BETWEEN
    hit = next(row for row in then["results"] if row["relative_path"] == "pricing.md")
    assert hit["version"] == {"from": FIRST, "current": False, "removed_since": False}


@pytest.mark.parametrize("mode", ["text", "hybrid"])
def test_a_document_gone_from_its_origin_is_found_in_the_past_only(
    region: Region, mode: str
) -> None:
    now = region.tools.search_context(region.kb, "heron adapter", mode, 5)
    then = region.tools.search_context(region.kb, "heron adapter", mode, 5, as_of=BETWEEN)
    assert "legacy.md" not in _paths(now)
    assert "legacy.md" in _paths(then)
    hit = next(row for row in then["results"] if row["relative_path"] == "legacy.md")
    assert hit["version"]["removed_since"] is True


def test_before_the_first_sync_nothing_is_found(region: Region) -> None:
    found = region.tools.search_context(
        region.kb, "enterprise otter heron", "hybrid", 5, as_of=BEFORE
    )
    assert found["results"] == []
    assert found["as_of"]["complete"] is False
    assert "past versions are kept from" in found["as_of"]["notes"][0]


def test_both_surfaces_answer_a_past_question_alike(region: Region) -> None:
    client = region.client()
    http = client.post(
        "/search", json={"query": "enterprise plan", "max_results": 5, "as_of": BETWEEN}
    ).json()
    mcp = region.tools.search_context(region.kb, "enterprise plan", "hybrid", 5, as_of=BETWEEN)
    assert [r["id"] if "id" in r else r["node_id"] for r in http["results"]] == [
        r["id"] if "id" in r else r["node_id"] for r in mcp["results"]
    ]
    assert http["as_of"] == mcp["as_of"]
    for bad in ("2999-01-01", "last tuesday"):
        refused = client.post("/search", json={"query": "x", "as_of": bad})
        with pytest.raises(ServiceError) as caught:
            region.tools.search_context(region.kb, "x", "hybrid", 5, as_of=bad)
        assert refused.status_code == 422
        assert refused.json()["detail"] == str(caught.value)


def test_a_batch_travels_too(region: Region) -> None:
    client = region.client()
    then = client.post(
        "/search/batch",
        json={"queries": ["enterprise plan", "heron adapter"], "as_of": BETWEEN},
    ).json()
    text = str(then["results"])
    assert "forty" in text and "heron" in text and "ninety" not in text


def test_listing_and_reading_a_document_as_it_was(region: Region) -> None:
    client = region.client()
    now = client.get("/documents").json()
    then = client.get("/documents", params={"as_of": BETWEEN}).json()
    assert {d["path"] for d in now["documents"]} == {"pricing.md", "stable.md"}
    assert {d["path"] for d in then["documents"]} == {"pricing.md", "stable.md", "legacy.md"}
    assert then == region.tools.list_documents(region.kb, as_of=BETWEEN)

    latest = client.get("/documents/content", params={"path": "pricing.md"}).json()
    past = client.get("/documents/content", params={"path": "pricing.md", "as_of": BETWEEN}).json()
    assert latest["content"] == NEW and "as_of" not in latest
    assert "forty" in past["content"] and "ninety" not in past["content"]
    assert past == region.tools.read_document(region.kb, "pricing.md", as_of=BETWEEN)
    gone = client.get("/documents/content", params={"path": "legacy.md", "as_of": BETWEEN})
    assert "heron" in gone.json()["content"]
    assert client.get("/documents/content", params={"path": "legacy.md"}).status_code == 404


def test_versions_are_listed_with_what_ended_each(region: Region) -> None:
    client = region.client()
    listed = client.get("/documents/versions", params={"path": "pricing.md"}).json()
    assert listed == region.tools.list_document_versions(region.kb, "pricing.md")
    assert [(v["from"], v["to"], v["current"], v["ended_because"]) for v in listed["versions"]] == [
        (SECOND, None, True, None),
        (FIRST, SECOND, False, "changed"),
    ]
    past = region.tools.read_document(region.kb, "pricing.md", as_of=listed["versions"][1]["as_of"])
    assert "forty" in past["content"]
    gone = region.tools.list_document_versions(region.kb, "legacy.md")
    assert gone["document"]["indexed_now"] is False
    assert [v["ended_because"] for v in gone["versions"]] == ["removed"]


def test_an_answer_reads_the_past_and_says_so(region: Region) -> None:
    client = region.client()
    now = client.post("/assistant/chat", json={"question": "What does the enterprise plan cost?"})
    then = client.post(
        "/assistant/chat",
        json={"question": "What does the enterprise plan cost?", "as_of": BETWEEN},
    )
    assert now.status_code == then.status_code == 200, then.text
    assert "ninety" in str(now.json()["citations"])
    past = then.json()
    assert "forty" in str(past["citations"]) and "ninety" not in str(past)
    assert past["as_of"]["instant"] == BETWEEN
    cited = next(c for c in past["citations"] if c.get("relative_path") == "pricing.md")
    assert cited["as_of"] == BETWEEN
    assert cited["version"]["current"] is False
    worded = region.tools.ask_knowledge_base(
        region.kb, "@asof 2026-04-01 What does the enterprise plan cost?"
    )
    assert worded["as_of"]["instant"] == "2026-04-01T23:59:59Z"
    assert "forty" in str(worded["citations"])
    assert time_travel.bound() is None


def test_an_archived_document_leaves_the_past_as_well(region: Region) -> None:
    region.tools.archive_documents(region.kb, ["pricing.md"], source_name="docs")
    region.sync(AFTER)
    then = region.tools.search_context(
        region.kb, "enterprise plan seat", "hybrid", 5, as_of=BETWEEN
    )
    assert "pricing.md" not in _paths(then)
    assert "forty" not in str(then["results"])


def test_with_history_off_a_past_question_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    region = Region(tmp_path, monkeypatch, history={"enabled": False})
    region.write("pricing.md", OLD)
    region.sync(FIRST, "full")
    region.write("pricing.md", NEW)
    region.sync(SECOND)
    assert region.tools.state.rows("SELECT count(*) AS n FROM document_versions")[0]["n"] == 0
    with pytest.raises(ServiceError) as caught:
        region.tools.search_context(region.kb, "enterprise", "hybrid", 5, as_of=BETWEEN)
    assert caught.value.code == "HISTORY_OFF"
    listed = region.tools.list_document_versions(region.kb, "pricing.md")
    assert listed["history"]["enabled"] is False and len(listed["versions"]) == 1


def test_a_workspace_search_and_the_answer_stream_travel(region: Region) -> None:
    client = region.client()
    found = client.post(
        "/search",
        json={"query": "enterprise plan", "knowledge_bases": ["*"], "as_of": BETWEEN},
    )
    assert found.status_code == 200, found.text
    assert "forty" in str(found.json()["results"]) and "ninety" not in str(found.json()["results"])
    assert found.json()["as_of"]["instant"] == BETWEEN
    streamed = client.post(
        "/assistant/chat/stream",
        json={"question": "What does the enterprise plan cost?", "as_of": BETWEEN},
    )
    assert "forty" in streamed.text and "ninety" not in streamed.text
