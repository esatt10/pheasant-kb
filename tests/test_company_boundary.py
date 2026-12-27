from __future__ import annotations

import re
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("cryptography")

from fastapi.routing import APIRoute  # noqa: E402

from pheasant.connections import oauth, providers, refresh, resolve, vault  # noqa: E402
from pheasant.persistence import workspace_scope  # noqa: E402
from pheasant.security import operations  # noqa: E402
from pheasant.security.permissions import HTTP_PERMISSIONS, MCP_PERMISSIONS  # noqa: E402
from pheasant.services import workspaces  # noqa: E402
from tests.test_entra_identity import TENANT  # noqa: E402
from tests.test_workspace_tenants import KB, ORG, region  # noqa: E402, F401

HOME_ONLY = ("guide.md", "rotates credentials nightly", "bob@example", "sue@example", "ghp_home")
REGION_ADDRESS = {"X-Pheasant-Knowledge-Base": "region"}
SKIPPED = ("/internal", "/auth", "/.well-known", "/tables", "/connections/oauth")
STREAMS = ("events", "stream", "wait")
HOME_VALUES = {
    "source_id": "docs",
    "source_name": "docs",
    "name": "docs",
    "source": "docs",
    "kb_id": "region",
    "knowledge_base": "region",
    "workspace_id": "region",
}


@pytest.fixture
def companies(region: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:  # noqa: F811
    monkeypatch.setenv("PHEASANT_CREDENTIAL_KEY", "a long shared value")
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    client, op = region["client"], region["op"]
    for email, organization, role in (
        ("kim@contoso.com", ORG, "Admin"),
        ("bob@example.com", None, "Contributor"),
        ("sue@example.com", None, "Reader"),
    ):
        body = {"email": email, "role": role}
        if organization:
            body["organization"] = organization
        granted = client.post("/access/grants", json=body, headers=op)
        assert granted.status_code == 200, granted.text
    return region


def _fill(path: str) -> str:
    return re.sub(r"\{(\w+)(:path)?\}", lambda found: HOME_VALUES.get(found[1], "x"), path)


def test_no_read_route_shows_another_company_anything(companies: dict[str, Any]) -> None:
    client, kim = companies["client"], companies["kim"]
    own = client.post("/search", json={"query": "zeppelin launch"}, headers=kim)
    assert "plan.md" in own.text
    client.post("/search", json={"query": "gateway credentials"}, headers=companies["bob"])
    seen = []
    for route in client.app.routes:
        if not isinstance(route, APIRoute) or "GET" not in route.methods:
            continue
        if route.path.startswith(SKIPPED) or any(word in route.path for word in STREAMS):
            continue
        for address in ({}, REGION_ADDRESS):
            answer = client.get(_fill(route.path), headers={**kim, **address})
            text = answer.text.lower()
            seen += [(route.path, bool(address), mark) for mark in HOME_ONLY if mark in text]
    assert seen == []


def test_the_operation_lists_name_real_operations() -> None:
    assert set(HTTP_PERMISSIONS) >= operations.REGION_HTTP
    assert set(MCP_PERMISSIONS) >= operations.REGION_MCP


def test_a_company_admin_cannot_change_the_region(companies: dict[str, Any]) -> None:
    client, kim = companies["client"], companies["kim"]
    for method, path in sorted(operations.REGION_HTTP):
        answer = client.request(method, _fill(path), json={}, headers=kim)
        assert answer.status_code == 403, (method, path, answer.text)
        assert answer.json()["code"] == "OPERATOR_REQUIRED", (method, path, answer.text)
    assert client.get("/access/disabled", headers=companies["op"]).status_code == 200
    assert client.get("/access", headers=kim).status_code == 200


def test_a_company_admin_cannot_change_the_region_over_mcp() -> None:
    from pheasant.mcp_server.authorization import authorized
    from pheasant.security.operations import RegionOperation

    def set_region_controls() -> str:
        return "changed"

    guarded = authorized(set_region_controls)
    assert guarded() == "changed"
    held = workspace_scope.bind_request("contoso", company_caller=True)
    try:
        with pytest.raises(RegionOperation, match="only the region's operator"):
            guarded()
    finally:
        workspace_scope.reset_request(held)


def test_each_company_reads_only_its_own_history(companies: dict[str, Any]) -> None:
    client, kim, op = companies["client"], companies["kim"], companies["op"]
    state = companies["tools"].state
    state.execute(
        "INSERT INTO audit_events(id, created_at, actor, auth_method, via, action, entity_type, "
        "entity_id, knowledge_base, details_json) VALUES('old', '2026-01-01T00:00:00Z', 'x', "
        "'local', 'api', 'legacy.event', 'setting', 'legacy', '', '{}')"
    )
    granted = client.post(
        "/access/grants",
        json={"email": "lee@contoso.com", "role": "Reader", "organization": ORG},
        headers=kim,
    )
    assert granted.status_code == 200, granted.text
    mine = client.get("/audit", headers=kim).json()["events"]
    assert [(e["action"], e["entity_id"]) for e in mine] == [("access.granted", "lee@contoso.com")]
    everything = client.get("/audit", params={"limit": 200}, headers=op).text
    assert "lee@contoso.com" in everything and "legacy.event" in everything
    assert "sue@example.com" in everything
    for kind in ("csv", "jsonl"):
        exported = client.get("/audit/export", params={"format": kind}, headers=kim)
        assert exported.status_code == 200, exported.text
        assert "lee@contoso.com" in exported.text
        assert "sue@example.com" not in exported.text and "legacy.event" not in exported.text


def test_a_company_admin_grants_only_inside_their_company(companies: dict[str, Any]) -> None:
    client, kim = companies["client"], companies["kim"]
    listed = client.get("/access", headers=kim).json()
    assert {p["tenant_id"] for p in listed["people"]} == {ORG}
    assert listed["operator_admins"] == []
    outside = client.post(
        "/access/grants",
        json={"email": "new@example.com", "role": "Reader", "organization": TENANT},
        headers=kim,
    )
    assert outside.status_code in {403, 404, 409}, outside.text
    held = client.get("/access", headers=companies["op"]).json()["people"]
    sue = next(p["id"] for p in held if p["email"] == "sue@example.com")
    removed = client.delete(f"/access/grants/{sue}", headers=kim)
    assert removed.status_code == 404, removed.text


def test_an_unreadable_directory_refuses_instead_of_guessing(
    companies: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, kim = companies["client"], companies["kim"]
    state = client.app.state.engine.state
    real = type(state).rows

    def unreadable(self: Any, sql: str, params: Any = ()) -> Any:
        if "FROM workspaces" in sql:
            raise RuntimeError("the directory is down")
        return real(self, sql, params)

    workspaces.invalidate()
    monkeypatch.setattr(type(state), "rows", unreadable)
    refused = client.post("/search", json={"query": "gateway"}, headers=kim)
    assert refused.status_code == 503, refused.text
    assert refused.json()["code"] == "WORKSPACE_DIRECTORY_UNAVAILABLE"
    assert refused.json()["retryable"] is True
    monkeypatch.setattr(type(state), "rows", real)
    answered = client.post("/search", json={"query": "zeppelin"}, headers=kim)
    assert answered.status_code == 200 and answered.json()["results"]


def _signing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_ID", "Iv1.client")
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_SECRET", "client-secret")
    monkeypatch.setattr(providers, "_request", lambda *a, **k: {"login": "octo"})
    monkeypatch.setattr(oauth, "_post", lambda url, form: {"access_token": "gho_" + form["code"]})


def _start(client: Any, who: dict[str, str]) -> str:
    started = client.post("/connections/oauth/start", json={"provider": "github"}, headers=who)
    assert started.status_code == 200, started.text
    return parse_qs(urlsplit(started.json()["authorize_url"]).query)["state"][0]


def _return(client: Any, state: str, code: str) -> str:
    back = client.get("/connections/oauth/callback", params={"state": state, "code": code})
    assert back.status_code == 303, back.text
    return str(back.headers["location"])


def test_a_sign_in_lands_in_the_company_that_started_it_once(
    companies: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _signing(monkeypatch)
    client, kim, op = companies["client"], companies["kim"], companies["op"]
    home, theirs = _start(client, op), _start(client, kim)
    assert "connected=github" in _return(client, theirs, "contoso")
    assert "connected=github" in _return(client, home, "home")
    assert "connection_error=" in _return(client, theirs, "again")
    state = companies["tools"].state
    with workspace_scope.pool():
        rows = {r.workspace_id: r for r in vault.all_rows(state) if r.status == "connected"}
    assert set(rows) == {"region", "contoso"}
    with resolve.acting_for("contoso"):
        assert resolve.connector_secret("GITHUB_TOKEN") == "gho_contoso"
    with resolve.acting_for("region"):
        assert resolve.connector_secret("GITHUB_TOKEN") == "gho_home"
    listed = client.get("/connections", headers=kim).json()["connections"]
    assert [c["name"] for c in listed] == ["github"]
    dropped = client.delete("/connections/github", headers=op)
    assert dropped.status_code == 200, dropped.text
    assert len(client.get("/connections", headers=kim).json()["connections"]) == 1


def test_a_sign_in_whose_starter_lost_the_role_stores_nothing(
    companies: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _signing(monkeypatch)
    client, kim, op = companies["client"], companies["kim"], companies["op"]
    pending = _start(client, kim)
    body = {"email": "kim@contoso.com", "role": "Reader", "organization": ORG}
    assert client.post("/access/grants", json=body, headers=op).status_code == 200
    assert "connection_error=" in _return(client, pending, "late")
    with workspace_scope.pool():
        assert [
            r for r in vault.all_rows(companies["tools"].state) if r.status == "connected"
        ] == []


def test_a_company_never_borrows_the_regions_credentials(
    companies: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant import git_auth

    monkeypatch.setenv("GITHUB_TOKEN", "ghp_home")
    with resolve.for_source(f"{KB}~notes"):
        assert resolve.is_customer()
        assert resolve.connector_secret("GITHUB_TOKEN") is None
        assert git_auth.credential("https://github.com/contoso/private") is None
    with resolve.for_source("docs"):
        assert resolve.connector_secret("GITHUB_TOKEN") == "ghp_home"
        assert git_auth.credential("https://github.com/home/private") is not None


def _held(state: Any, key: vault.VaultKey, version: int = 2) -> vault.Connection:
    with workspace_scope.bind("contoso"):
        return vault.put(
            state,
            key=key,
            name="hub",
            provider="github",
            method="oauth",
            secret={"refresh_token": "r0", "access_token": "a0"},
            details={},
            now="2026-12-26T00:00:00Z",
            envelope_version=version,
        )


def test_eight_renewals_at_once_spend_one_refresh_token(companies: dict[str, Any]) -> None:
    state = companies["tools"].state
    key = resolve.key()
    row = _held(state, key)
    spent: list[str] = []
    answers: list[Any] = []

    def redeem(held: dict[str, Any]) -> dict[str, Any]:
        spent.append(held["refresh_token"])
        time.sleep(0.3)
        return {"refresh_token": "r1", "access_token": "a1", "fresh": True}

    def renew() -> None:
        answers.append(
            refresh.renewed(
                state,
                row,
                key=key,
                single_use=True,
                version=2,
                redeem=redeem,
                usable=lambda fields: bool(fields.get("fresh")),
            )["access_token"]
        )

    threads = [threading.Thread(target=renew) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert spent == ["r0"] and answers == ["a1"] * 8


def test_a_renewal_that_never_answered_is_not_repeated(companies: dict[str, Any]) -> None:
    state = companies["tools"].state
    key = resolve.key()
    row = _held(state, key)

    def broken(held: dict[str, Any]) -> dict[str, Any]:
        raise TimeoutError("no answer")

    common = {"key": key, "single_use": True, "version": 2, "usable": lambda fields: False}
    with pytest.raises(TimeoutError):
        refresh.renewed(state, row, redeem=broken, **common)
    with pytest.raises(refresh.RefreshUncertain, match="sign in again"):
        refresh.renewed(state, row, redeem=lambda held: held, **common)


def test_a_sealed_row_opens_only_where_it_was_sealed(
    companies: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    state = companies["tools"].state
    old = resolve.key()
    row = _held(state, old)
    assert vault.unseal(old, row)["access_token"] == "a0"
    with pytest.raises(vault.VaultUnavailable):
        vault.unseal(old, replace(row, workspace_id="region"))
    monkeypatch.setenv("PHEASANT_CREDENTIAL_KEY", "the next key value")
    monkeypatch.setenv("PHEASANT_CREDENTIAL_KEY_PREVIOUS", "a long shared value")
    resolve.invalidate()
    new = vault.resolve_key(None, None, create=False)
    assert vault.unseal(new, row)["access_token"] == "a0"
    with workspace_scope.pool():
        moved = vault.reseal(state, new)
    assert moved["resealed"] == ["contoso/hub"]
    monkeypatch.delenv("PHEASANT_CREDENTIAL_KEY_PREVIOUS")
    alone = vault.resolve_key(None, None, create=False)
    with workspace_scope.pool():
        kept = vault.get_exact(state, "hub", "contoso")
    assert vault.unseal(alone, kept)["access_token"] == "a0"
