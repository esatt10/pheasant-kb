from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")

from fastapi.testclient import TestClient  # noqa: E402

from pheasant.api.app import create_app  # noqa: E402
from pheasant.config.schema import PheasantConfig  # noqa: E402
from pheasant.mcp_server.tools import PheasantTools  # noqa: E402
from pheasant.persistence import workspace_scope  # noqa: E402
from pheasant.services import briefs, kb_scope, workspaces  # noqa: E402
from pheasant.telemetry.usage import METER  # noqa: E402
from tests.test_entra_identity import BASE, CLIENT, TENANT, Tenant  # noqa: E402

ORG = "99999999-8888-7777-6666-555555555555"
OPERATOR = "00000000-0000-0000-0000-0000000000a0"
HEADER = "X-Pheasant-Knowledge-Base"
KB = "contoso-docs"
HOME = {"guide.md": "# Gateway\n\nThe gateway rotates credentials nightly.\n"}
CONTOSO = {"plan.md": "# Zeppelin\n\nThe zeppelin launch window opens on the ninth.\n"}


def _write(root: Path, files: dict[str, str]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / name).write_bytes(text.encode("utf-8"))


def _config(root: Path) -> PheasantConfig:
    for name in ("ws", "state", "exports"):
        (root / name).mkdir(parents=True, exist_ok=True)
    _write(root / "ws" / "home", HOME)
    _write(root / "ws" / "contoso", CONTOSO)
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "region",
                "defaults": "standalone",
                "workspace_root": str(root / "ws"),
                "state_path": str(root / "state"),
                "exports_path": str(root / "exports"),
            },
            "storage": {"row_security": True, "graph_snapshots": False},
            "observability": {"usage": True},
            "agents": {"schedules_enabled": True},
            "security": {
                "api_auth": {"token_env": "PHEASANT_API_TOKEN"},
                "entra": {
                    "enabled": True,
                    "tenant_id": TENANT,
                    "client_id": CLIENT,
                    "public_url": "https://region.example.test",
                    "delegated_access": True,
                    "role_assignments": {OPERATOR: "Admin"},
                },
            },
            "sources": [
                {
                    "name": "docs",
                    "type": "markdown_folder",
                    "path": str(root / "ws" / "home"),
                    "include": ["**/*.md"],
                }
            ],
        }
    )
    config.artifacts.index_on_save = False
    return config


def _person(tenant: Tenant, name: str, n: int, tid: str = TENANT) -> dict[str, str]:
    signed = tenant.sign(
        tenant.claims(
            oid=f"00000000-0000-0000-0000-{n:012d}",
            preferred_username=name,
            roles=[],
            tid=tid,
            iss=f"https://login.microsoftonline.com/{tid}/v2.0",
        )
    )
    return {"Authorization": f"Bearer {signed}"}


@pytest.fixture
def region(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    from pheasant.security import entra

    tenant = Tenant()
    monkeypatch.setattr(entra, "_http_json", tenant.http)
    monkeypatch.setenv("PHEASANT_API_TOKEN", "shared-admin")
    config = _config(tmp_path)
    tools = PheasantTools(config)
    tools.engine.sync_source("docs", "full")
    app = create_app(config, config_path=str(tmp_path / "pheasant.yaml"))
    client = TestClient(app, base_url=BASE, follow_redirects=False)
    client.__enter__()
    op = {
        "Authorization": "Bearer "
        + tenant.sign(tenant.claims(oid=OPERATOR, preferred_username="op@host.example", roles=[]))
    }
    created = client.post(
        "/workspaces",
        json={"workspace_id": "contoso", "name": "Contoso", "tenant_id": ORG},
        headers=op,
    )
    assert created.status_code == 200, created.text
    kb = client.post("/knowledge-bases", json={"name": KB, "workspace": "contoso"}, headers=op)
    assert kb.status_code == 200, kb.text
    assert client.patch("/workspaces/contoso", json={"home_kb": KB}, headers=op).status_code == 200
    with workspace_scope.pool():
        tools.register_source(
            KB,
            "notes",
            "markdown_folder",
            path=str(tmp_path / "ws" / "contoso"),
            include=["**/*.md"],
        )
    tools.engine.sync_source(f"{KB}~notes", "full")
    kb_scope.invalidate()
    workspaces.invalidate()
    connected = client.post(
        "/access/organizations", json={"tenant_id": ORG, "workspace": "contoso"}, headers=op
    )
    assert connected.status_code == 200, connected.text
    for email, organization in (("kim@contoso.com", ORG), ("bob@example.com", None)):
        body = {"email": email, "role": "Reader"}
        if organization:
            body["organization"] = organization
        granted = client.post("/access/grants", json=body, headers=op)
        assert granted.status_code == 200, granted.text
    yield {
        "client": client,
        "tools": tools,
        "op": op,
        "kim": _person(tenant, "kim@contoso.com", 20, ORG),
        "bob": _person(tenant, "bob@example.com", 21),
    }
    client.__exit__(None, None, None)
    app.state.engine.close()
    tools.engine.close()
    METER.unbind()
    workspace_scope.configure("")


def _paths(payload: dict[str, Any]) -> set[str]:
    return {str(hit.get("relative_path") or hit.get("path") or "") for hit in payload["results"]}


def test_a_connected_tenant_lands_in_its_workspace(region: dict[str, Any]) -> None:
    client = region["client"]
    kim = client.get("/workspaces/current", headers=region["kim"]).json()
    assert kim["workspace_id"] == "contoso" and kim["knowledge_bases"] == [KB]
    bob = client.get("/workspaces/current", headers=region["bob"]).json()
    assert bob["workspace_id"] != "contoso" and bob["default"] is True
    listed = client.get("/workspaces", headers=region["kim"]).json()
    assert [w["workspace_id"] for w in listed["workspaces"]] == ["contoso"]


def test_each_company_reads_only_its_own_content(region: dict[str, Any]) -> None:
    client = region["client"]
    kim = client.post("/search", json={"query": "zeppelin launch"}, headers=region["kim"])
    assert kim.status_code == 200, kim.text
    assert _paths(kim.json()) == {"plan.md"}
    gateway = client.post("/search", json={"query": "gateway credentials"}, headers=region["kim"])
    assert _paths(gateway.json()) == set()
    bob = client.post("/search", json={"query": "gateway credentials"}, headers=region["bob"])
    assert _paths(bob.json()) == {"guide.md"}
    across = client.post(
        "/search", json={"query": "zeppelin launch"}, headers={**region["bob"], HEADER: KB}
    )
    assert across.status_code == 404
    back = client.post(
        "/search", json={"query": "gateway"}, headers={**region["kim"], HEADER: "region"}
    )
    assert back.status_code == 404


def test_only_the_operator_manages_workspaces(region: dict[str, Any]) -> None:
    client = region["client"]
    refused = client.post("/workspaces", json={"workspace_id": "globex"}, headers=region["kim"])
    assert refused.status_code == 403
    taken = client.post(
        "/workspaces", json={"workspace_id": "globex", "tenant_id": ORG}, headers=region["op"]
    )
    assert taken.status_code == 409 and taken.json()["code"] == "WORKSPACE_CONFLICT"


def test_a_suspended_workspace_reads_nothing(region: dict[str, Any]) -> None:
    client = region["client"]
    suspended = client.patch(
        "/workspaces/contoso", json={"status": "suspended"}, headers=region["op"]
    )
    assert suspended.status_code == 200, suspended.text
    workspaces.invalidate()
    kim = client.post("/search", json={"query": "zeppelin launch"}, headers=region["kim"])
    assert kim.status_code == 200, kim.text
    assert kim.json()["results"] == [] and kim.json()["counts"]["text"] == 0


def test_usage_is_metered_per_workspace(region: dict[str, Any]) -> None:
    client = region["client"]
    region["tools"].engine.sync_source(f"{KB}~notes", "full")
    for _ in range(2):
        client.post("/search", json={"query": "zeppelin"}, headers=region["kim"])
    client.post("/search", json={"query": "gateway"}, headers=region["bob"])
    seen = client.get("/usage", params={"days": 2}, headers=region["op"]).json()
    by = {row["workspace"]: row for row in seen["meters"]["by_workspace"]}
    assert by["contoso"]["searches"] == 2 and by["contoso"]["chunks_indexed"] >= 1
    assert by["region"]["searches"] == 1
    assert seen["totals"]["searches"] == 3
    assert {c["channel"] for c in seen["by_channel"]} <= {"api", "ui", "mcp"}


def test_agents_of_one_company_see_nothing_of_another(region: dict[str, Any]) -> None:
    client, kim, bob, op = (region[name] for name in ("client", "kim", "bob", "op"))
    contoso = {**op, HEADER: KB}
    left = client.post(
        "/artifacts/findings",
        json={
            "agent": "codex",
            "findings": [
                {
                    "text": "The zeppelin launch window opens on the ninth",
                    "evidence": [{"source": "notes", "path": "plan.md"}],
                }
            ],
        },
        headers=contoso,
    )
    assert left.status_code == 200, left.text
    note = left.json()["findings"][0]
    shared = client.post(
        f"/artifacts/records/{note['id']}/review",
        json={"action": "confirm", "version": note["version"]},
        headers=contoso,
    )
    assert shared.status_code == 200, shared.text
    job = client.post(
        "/agent-jobs", json={"task": "Plan the zeppelin launch", "parts": ["dates"]}, headers=kim
    )
    assert job.status_code == 200, job.text
    space = job.json()["job"]
    brief = {"task": "Plan the zeppelin launch window"}
    ask = {"text": "Every day at 8, tell me about the zeppelin launch"}
    card = client.post("/schedules", json=ask, headers=kim)
    assert card.status_code == 200, card.text
    ask["confirm"] = card.json()["card"]["confirm"]
    task = client.post("/schedules", json=ask, headers=kim).json()["schedule"]["id"]
    told = client.post("/briefs", json=brief, headers=kim).json()
    assert "ninth" in told["text"] and {s["title"] for s in told["sections"]} >= {briefs.PAGES}
    assert client.get(f"/agent-jobs/{space}", headers=kim).status_code == 200

    def reads(headers: dict[str, str]) -> list[Any]:
        return [
            client.post("/briefs", json=brief, headers=headers),
            client.post("/briefs/hook", json=brief, headers=headers),
            client.get("/artifacts/findings?state=shared", headers=headers),
            client.get(f"/artifacts/findings/{note['id']}", headers=headers),
            client.post(
                f"/artifacts/findings/{note['id']}/flag", json={"reason": "wrong"}, headers=headers
            ),
            client.get("/changes", headers=headers),
            client.get("/agent-jobs", headers=headers),
            client.get(f"/agent-jobs/{space}", headers=headers),
            client.post(f"/agent-jobs/{space}/claim", json={}, headers=headers),
            client.post(f"/agent-jobs/{space}/close", headers=headers),
            client.get("/prepared", headers=headers),
            client.get("/schedules", headers=headers),
            client.get(f"/schedules/{task}", headers=headers),
            client.get(f"/schedules/{task}/results", headers=headers),
            client.post(f"/schedules/{task}/run", headers=headers),
            client.delete(f"/schedules/{task}", headers=headers),
        ]

    assert client.get("/documents/plan.md/reliance", headers=kim).status_code == 200
    assert client.get("/documents/plan.md/reliance", headers=bob).status_code == 404

    for answer in reads(bob):
        assert answer.status_code in (200, 403, 404), answer.text
        for word in ("ninth", "plan.md", KB):
            assert word not in answer.text, answer.request.url
        if answer.status_code == 200:
            assert not {note["id"], space, task} & set(answer.text.split('"'))
    assert [answer.status_code for answer in reads({**bob, HEADER: KB})] == [404] * 16
