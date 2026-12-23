from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pheasant.services import kb_scope
from tests.test_composed_kb_reads import Region, region  # noqa: F401
from tests.test_composed_kb_storage import _built, _index, _search


def _folder(tmp_path: Path, word: str = "quokka") -> Path:
    folder = tmp_path / "ws" / "manual"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "guide.md").write_text(f"# Guide\n\n{word} budget", encoding="utf-8")
    return folder


def _register(region: Region, headers: dict[str, str], who: str, path: Path) -> dict[str, Any]:  # noqa: F811
    made = region.as_(who).post(
        "/sources",
        headers=headers,
        json={
            "name": "manual",
            "type": "document_folder",
            "path": str(path),
            "include": ["**/*.md"],
            "sync_now": True,
            "wait": True,
        },
    )
    assert made.status_code == 200, made.text
    kb_scope.invalidate()
    return made.json()


def test_a_source_added_in_a_built_knowledge_base_is_ingested_there(
    region: Region,  # noqa: F811
    tmp_path: Path,
) -> None:
    headers = _built(region, "shared")
    client = region.as_("shared")
    folder = _folder(tmp_path)
    made = _register(region, headers, "shared", folder)
    assert (made["knowledge_base"], made["source"]["name"]) == ("launch", "launch~manual")
    assert [h["knowledge_base"] for h in _search(region, "shared", headers, "quokka")]
    for other in (None, "engineering", "delivery"):
        assert not _search(region, "shared", region.headers("shared", other), "quokka")

    pipelines = client.get("/sync/pipelines", headers=headers).json()["pipelines"]
    assert [p["name"] for p in pipelines] == ["launch~manual"]
    paused = client.patch("/sync/pipelines/launch~manual", headers=headers, json={"paused": True})
    assert paused.status_code == 200, paused.text
    client.patch("/sync/pipelines/launch~manual", headers=headers, json={"paused": False})

    (folder / "guide.md").write_text("# Guide\n\nzebrafish budget", encoding="utf-8")
    again = client.post("/sync/launch~manual", headers=headers, json={"wait": True})
    assert again.status_code == 200, again.text
    assert _search(region, "shared", headers, "zebrafish")
    assert not _search(region, "shared", headers, "quokka")

    gone = client.delete("/sources/launch~manual", headers=headers)
    assert gone.status_code == 200, gone.text
    kb_scope.invalidate()
    assert not _search(region, "shared", headers, "zebrafish")


def test_only_the_person_who_built_it_reaches_its_sources(
    region: Region,  # noqa: F811
    tmp_path: Path,
) -> None:
    first, second = _built(region, "shared"), _built(region, "entra")
    _register(region, first, "shared", _folder(tmp_path))
    client = region.as_("entra")
    assert not _search(region, "entra", second, "quokka")
    listed = client.get("/sources", headers=second).json()
    assert "launch~manual" not in {row["name"] for row in listed}
    for method, path in (
        ("DELETE", "/sources/launch~manual"),
        ("POST", "/sync/launch~manual"),
        ("PATCH", "/sync/pipelines/launch~manual"),
    ):
        refused = client.request(method, path, headers=second, json={})
        assert refused.status_code >= 400, (path, refused.text)
    plain = region.headers("entra")
    assert not _search(region, "entra", plain, "quokka")
    assert region.state.get_source("launch~manual")


def test_quick_add_and_page_edits_stay_in_the_built_knowledge_base(
    region: Region,  # noqa: F811
) -> None:
    headers = _built(region, "shared")
    client = region.as_("shared")
    added = client.post(
        "/sources/quick-add",
        headers=headers,
        json={"target": "https://example.com/handbook", "sync_now": False},
    )
    assert added.status_code == 200, added.text
    held = region.state.rows("SELECT id FROM sources WHERE knowledge_base_id='launch'")
    name = held[0]["id"]
    assert len(held) == 1 and name.startswith("launch~")
    more = client.post(
        f"/sources/{name}/urls",
        headers=headers,
        json={"add": ["https://example.com/policies"], "sync_now": False},
    )
    assert more.status_code == 200, more.text


def test_syncing_everything_reaches_only_what_it_holds(
    region: Region,  # noqa: F811
    tmp_path: Path,
) -> None:
    headers = _built(region, "shared")
    client = region.as_("shared")
    assert client.post("/sync", headers=headers, json={}).json()["sources"] == []
    _register(region, headers, "shared", _folder(tmp_path))
    ran = client.post("/sync", headers=headers, json={"wait": False})
    assert ran.status_code == 200, ran.text
    assert ran.json()["sources"] == ["launch~manual"]


@pytest.fixture
def agent(region: Region):  # noqa: F811
    from pheasant.mcp_server.kb_binding import bound_to
    from pheasant.mcp_server.tools import PheasantTools
    from pheasant.security.identity import (
        API_TOKEN,
        SHARED_TOKEN_PRINCIPAL,
        Identity,
        bind_identity,
        reset_identity,
    )

    region.compose("shared", "launch")
    tools = PheasantTools(region.app.state.config)

    def call(operation: str, **kwargs: Any) -> Any:
        named = {"knowledge_base": "launch", **kwargs}
        with bound_to(operation, named, tools.services):
            return getattr(tools, operation)(**named)

    call.services = tools.services
    identity = bind_identity(Identity(SHARED_TOKEN_PRINCIPAL, API_TOKEN, roles=("Admin",)))
    caps = kb_scope.bind_capabilities({"composition_v1"})
    yield call
    kb_scope.unbind_capabilities(caps)
    reset_identity(identity)


def test_agents_add_sources_to_a_built_knowledge_base(
    region: Region,  # noqa: F811
    agent: Any,
    tmp_path: Path,
) -> None:
    made = agent(
        "register_source",
        name="manual",
        source_type="document_folder",
        path=str(_folder(tmp_path)),
        include=["**/*.md"],
    )
    assert (made["knowledge_base"], made["source"]["name"]) == ("launch", "launch~manual")
    added = agent("add_source", target="https://example.com/handbook", sync_now=False)
    assert all(row["name"].startswith("launch~") for row in added["sources"])
    names = {p["name"] for p in agent("list_sync_pipelines")["pipelines"]}
    assert "launch~manual" in names and len(names) == 2
    assert agent("describe_sync_pipeline", source_name="launch~manual")["name"] == "launch~manual"
    _index(region, "launch~manual")
    headers = region.headers("shared", "launch")
    assert _search(region, "shared", headers, "quokka")
    with pytest.raises(ValueError):
        agent("sync_source", source_name="engineering~docs")


def test_agents_capture_a_page_into_a_built_knowledge_base(
    region: Region,  # noqa: F811
    agent: Any,
) -> None:
    service = pytest.importorskip("pheasant_capture.service")

    def capture(knowledge_base: str) -> Any:
        return service.capture(
            agent.services,
            service.CaptureRequest(
                url="https://example.com/a",
                title="A",
                markdown="# A\n\nquokka page",
                knowledge_base=knowledge_base,
            ),
        )

    kept = capture("launch")
    assert (kept["knowledge_base"], kept["source"]) == ("launch", "launch~captures")
    listed = service.list_captures(agent.services, knowledge_base="launch")
    assert [row["capture_id"] for row in listed["captures"]] == [kept["capture_id"]]
    _index(region, "launch~captures")
    headers = region.headers("shared", "launch")
    assert _search(region, "shared", headers, "quokka")
    assert service.delete_capture(agent.services, kept["capture_id"])["deleted"]


def test_a_gtm_collection_belongs_to_the_built_knowledge_base_it_is_made_in(
    region: Region,  # noqa: F811
) -> None:
    pytest.importorskip("pheasant_gtm")
    headers = _built(region, "shared")
    client = region.as_("shared")
    made = client.post(
        "/gtm/collections",
        headers=headers,
        json={
            "name": "prospects",
            "company_id": "acme",
            "sync_now": False,
            "target": {
                "company": "Acme",
                "website": "https://acme.example",
                "urls": ["https://acme.example"],
                "search": False,
            },
        },
    )
    assert made.status_code < 300, made.text
    held = region.state.rows("SELECT id FROM sources WHERE knowledge_base_id='launch'")
    assert [row["id"] for row in held] == ["launch~prospects"]
    read = client.get("/gtm/collections/launch~prospects", headers=headers)
    assert read.status_code == 200, read.text
