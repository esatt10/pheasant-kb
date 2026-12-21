from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")

from fastapi.testclient import TestClient  # noqa: E402

from pheasant.api.app import create_app  # noqa: E402
from pheasant.api.local_account_routes import COOKIE  # noqa: E402
from pheasant.config.schema import PheasantConfig  # noqa: E402
from pheasant.mcp_server.tools import PheasantTools  # noqa: E402
from pheasant.security import entra  # noqa: E402
from pheasant.security.identity import Identity, bind_identity, reset_identity  # noqa: E402
from pheasant.services import kb_scope, local_account  # noqa: E402
from tests.conftest import seed_source  # noqa: E402
from tests.test_entra_identity import CLIENT, TENANT  # noqa: E402
from tests.test_entra_identity import Tenant as FakeIssuer  # noqa: E402

BASE = "http://localhost:8765"
SHARED = "composed-shared-token"
PASSWORD = "composed local password"
CAPS = "composition_v1"
SIGN_INS = ("local", "shared", "entra")


def _config(tmp_path: Path) -> PheasantConfig:
    for name in ("ws", "state", "exports"):
        (tmp_path / name).mkdir(exist_ok=True)
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "kb",
                "defaults": "standalone",
                "workspace_root": str(tmp_path / "ws"),
                "state_path": str(tmp_path / "state"),
                "exports_path": str(tmp_path / "exports"),
            },
            "knowledge_bases": {"enabled": True},
            "security": {
                "api_auth": {"token_env": "PHEASANT_API_TOKEN"},
                "entra": {
                    "enabled": True,
                    "tenant_id": TENANT,
                    "client_id": CLIENT,
                    "public_url": BASE,
                },
            },
            "sources": [],
        }
    )


def _doc(state: Any, doc_id: str, source: str, path: str, text: str) -> None:
    state.execute(
        "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256,size_bytes)"
        " VALUES(?,?,?,?,?,?,?)",
        (doc_id, source, "document", path, path, f"sha-{doc_id}", len(text)),
    )
    state.execute(
        "INSERT INTO chunks_fts(chunk_id,source_id,artifact_id,text) VALUES(?,?,?,?)",
        (f"chunk-{doc_id}", source, doc_id, text),
    )


class Region:
    def __init__(self, app: Any, client: TestClient, issuer: FakeIssuer) -> None:
        self.app = app
        self.client = client
        self.issuer = issuer
        self.state = app.state.state

    def headers(self, who: str, kb: str | None = None) -> dict[str, str]:
        found = {"x-pheasant-capabilities": CAPS, "Origin": BASE}
        if kb:
            found["x-pheasant-knowledge-base"] = kb
        if who == "shared":
            found["Authorization"] = f"Bearer {SHARED}"
        elif who == "entra":
            found["Authorization"] = "Bearer " + self.issuer.sign(
                self.issuer.claims(roles=["Contributor"])
            )
        return found

    def as_(self, who: str) -> TestClient:
        if who == "local":
            self.client.cookies.set(COOKIE, self.local_session)
        else:
            self.client.cookies.clear()
        return self.client

    def compose(self, who: str, name: str, active: str | None = "engineering") -> Any:
        client = self.as_(who)
        headers = self.headers(who, active)
        preview = client.post(
            "/scope-plans/union",
            headers=headers,
            json={
                "id": name,
                "origins": ["engineering", "delivery"],
                "expected": 0,
                "idempotency_key": f"key-{name}",
            },
        )
        if preview.status_code != 200:
            return preview
        body = preview.json()
        return client.post(
            f"/scope-plans/{body['plan_id']}/apply",
            headers=headers,
            json={**body["apply_body"], "preview_token": body["token"]},
        )


@pytest.fixture
def region(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    issuer = FakeIssuer()
    monkeypatch.setattr(entra, "_http_json", issuer.http)
    monkeypatch.setenv("PHEASANT_API_TOKEN", SHARED)
    monkeypatch.setenv("PHEASANT_ENTRA_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("PHEASANT_FLUID_PILOT", "1")
    monkeypatch.setenv("PHEASANT_LOCAL_ACCOUNTS", "1")
    app = create_app(_config(tmp_path), config_path=str(tmp_path / "pheasant.yaml"))
    with TestClient(
        app, base_url=BASE, follow_redirects=False, client=("127.0.0.1", 4321)
    ) as client:
        found = Region(app, client, issuer)
        auth = {"Authorization": f"Bearer {SHARED}"}
        for kb, source, text in (
            ("engineering", "engineering~docs", "scanner firmware engineeringnote"),
            ("delivery", "delivery~plans", "friday cutover deliveryplan"),
        ):
            made = client.post(
                "/knowledge-bases", headers=auth, json={"name": kb, "visibility": "everyone"}
            )
            assert made.status_code == 200, made.text
            seed_source(found.state, source, kb)
            for i in (1, 2):
                _doc(found.state, f"{kb}-{i}", source, f"notes/{kb}-{i}.md", f"{text}{i}")
        kb_scope.invalidate()
        token = local_account.bootstrap(found.state, ["engineering", "delivery"])
        local_account.enroll(found.state, token, PASSWORD)
        login = client.post(
            "/auth/local/login", headers={"Origin": BASE}, json={"password": PASSWORD}
        )
        assert login.status_code in (200, 204), login.text
        found.local_session = client.cookies.get(COOKIE)
        assert found.local_session
        client.cookies.clear()
        yield found
    app.state.engine.close()


@pytest.mark.parametrize("who", SIGN_INS)
def test_builder_save_succeeds_under_every_sign_in(region: Region, who: str) -> None:
    applied = region.compose(who, f"launch-{who}")
    assert applied.status_code == 200, applied.text


@pytest.mark.parametrize("who", SIGN_INS)
def test_every_read_route_answers_for_a_composed_kb(region: Region, who: str) -> None:
    name = f"launch-{who}"
    assert region.compose(who, name).status_code == 200
    client = region.as_(who)
    headers = region.headers(who, name)
    overview = client.get("/knowledge-base/overview", headers=headers)
    assert overview.status_code == 200, overview.text
    body = overview.json()
    assert body["kind"] == "composed"
    assert body["origins"] == ["delivery", "engineering"]
    assert body["selectors"]
    assert body["file_count"] == 4
    assert body["revision"] == 1
    assert len(body["digest"]) == 64
    for path in (
        "/sources",
        "/documents",
        "/documents/tree",
        "/taxonomy",
        "/graph",
        "/graph/diagnostics",
        "/documents/tree?source_name=delivery~plans",
    ):
        answer = client.get(path, headers=headers)
        assert answer.status_code == 200, (path, answer.text)
    sources = client.get("/sources", headers=headers).json()
    assert {s["name"] for s in sources} == {"engineering~docs", "delivery~plans"}
    tree = client.get("/documents/tree?source_name=delivery~plans&path=notes", headers=headers)
    assert [f["path"] for f in tree.json()["files"]] == [
        "notes/delivery-1.md",
        "notes/delivery-2.md",
    ]
    outside = client.get("/documents/tree?source_name=other~src", headers=headers)
    assert outside.status_code == 404
    assert client.get("/documents", headers=headers).json()["total"] == 4
    found = client.post("/search", headers=headers, json={"query": "deliveryplan1"})
    assert found.status_code == 200, found.text
    assert [h["artifact_id"] for h in found.json()["results"]] == ["delivery-1"]
    chat = client.post("/assistant/chat", headers=headers, json={"question": "deliveryplan1"})
    assert chat.status_code == 200, chat.text
    part = client.post("/assistant/chat", headers=headers, json={"question": "@pheasant overview"})
    assert part.status_code == 200, part.text
    assert "Composed from `delivery`, `engineering`: 4 files" in part.json()["answer"]


@pytest.mark.parametrize("who", SIGN_INS)
def test_only_writes_are_refused_on_a_composed_kb(region: Region, who: str) -> None:
    name = f"launch-{who}"
    assert region.compose(who, name).status_code == 200
    client = region.as_(who)
    headers = region.headers(who, name)
    for method, path, body in (
        ("POST", "/sources", {"name": "x", "type": "folder", "path": "/tmp"}),
        ("DELETE", "/sources/engineering~docs", None),
        ("PATCH", f"/knowledge-bases/{name}", {"description": "no"}),
    ):
        refused = client.request(method, path, headers=headers, json=body)
        assert refused.status_code == 422, (path, refused.text)
        assert refused.json()["code"] == "READ_ONLY_COMPOSITION"


def test_a_local_account_lists_the_compositions_it_created(region: Region) -> None:
    assert region.compose("local", "launch-mine").status_code == 200
    client = region.as_("local")
    listed = client.get("/knowledge-bases", headers=region.headers("local"))
    assert "launch-mine" in {kb["id"] for kb in listed.json()["knowledge_bases"]}
    assert local_account.allowed_kbs(region.state) == {"engineering", "delivery"}


def test_a_failed_builder_save_names_its_reason(region: Region) -> None:
    client = region.as_("shared")
    refused = client.post(
        "/scope-plans/union",
        headers=region.headers("shared"),
        json={"id": "lonely", "origins": [], "expected": 0, "idempotency_key": "k"},
    )
    assert refused.status_code == 400
    assert refused.json()["code"] == "COMPOSITION_PLAN_REFUSED"
    assert "origin" in refused.json()["detail"]


def test_mcp_lists_searches_answers_and_explains_a_composed_kb(region: Region) -> None:
    assert region.compose("entra", "launch-mcp").status_code == 200
    tools = PheasantTools(region.app.state.config)
    person = Identity(
        principal="alice@example.com",
        method="entra_token",
        roles=("Contributor",),
        tenant_id=TENANT,
    )
    token = bind_identity(person)
    capability = kb_scope.bind_capabilities({CAPS})
    try:
        listed = tools.list_documents("launch-mcp")
        assert listed["total"] == 4
        found = tools.search_context("launch-mcp", "engineeringnote1", composition_v1=True)
        assert [h["artifact_id"] for h in found["results"]] == ["engineering-1"]
        answer = tools.ask_knowledge_base("launch-mcp", "engineeringnote1", composition_v1=True)
        assert answer.get("answer") is not None
        explained = tools.describe_knowledge_base("launch-mcp")
        assert explained["kind"] == "composed"
        assert explained["file_count"] == 4
    finally:
        kb_scope.unbind_capabilities(capability)
        reset_identity(token)
