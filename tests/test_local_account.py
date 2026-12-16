"""Local enrollment accepts one operator credential and stays loopback scoped."""

import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from starlette.requests import Request

from pheasant.api.local_account_routes import local_request
from pheasant.persistence.state_store import StateStore
from pheasant.services import local_account


def test_local_enrollment_and_loopback_boundary(monkeypatch):
    monkeypatch.setenv("PHEASANT_LOCAL_ACCOUNTS", "1")
    monkeypatch.setattr(local_account.secrets, "token_bytes", lambda _: bytes(16))
    monkeypatch.setattr(local_account.secrets, "token_hex", lambda _: "local-test-subject")
    state = StateStore()
    try:
        state.execute(
            "INSERT INTO auth_tokens(id,kind,secret_hash,created_at,expires_at) VALUES(?,?,?,?,?)",
            (
                "test",
                "local_bootstrap",
                hashlib.sha256(b"test-only").hexdigest(),
                datetime.now(UTC).isoformat(),
                (datetime.now(UTC) + timedelta(minutes=1)).isoformat(),
            ),
        )
        local_account.enroll(state, "pht_test_test-only", "test password only")
        with pytest.raises(ValueError):
            local_account.enroll(state, "pht_test_test-only", "test password only")
        issued = {}

        def issue(_state, **kwargs):
            issued.update(kwargs)
            return "test-session", {}

        monkeypatch.setattr(local_account.auth_tokens, "issue", issue)
        assert local_account.login(state, "test password only") == "test-session"
        assert (
            issued["roles"] == ("Reader",) and issued["data"]["tenant_id"] == local_account.TENANT
        )
        with pytest.raises(ValueError):
            local_account.login(state, "wrong password")
    finally:
        state.close()

    def request(peer, origin):
        return Request(
            {
                "type": "http",
                "method": "POST",
                "scheme": "http",
                "path": "/",
                "headers": [(b"host", b"localhost:8765"), (b"origin", origin.encode())],
                "client": (peer, 1234),
                "server": ("localhost", 8765),
                "query_string": b"",
            }
        )

    assert local_request(request("127.0.0.1", "http://localhost:8765"), origin=True)
    assert not local_request(request("127.0.0.1", "http://evil.test"), origin=True)
    assert not local_request(request("172.19.0.1", "http://localhost:8765"), origin=True)
    monkeypatch.setenv("PHEASANT_LOCAL_DOCKER_GATEWAY", "172.19.0.1")
    assert local_request(request("172.19.0.1", "http://localhost:8765"), origin=True)
    assert not local_request(request("172.19.0.2", "http://localhost:8765"), origin=True)


def test_local_cookie_precedes_shared_token_and_enforces_csrf():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from pheasant.api.auth import install_guard
    from pheasant.security.identity import API_TOKEN, LOCAL_SESSION, Identity, current_identity

    local = Identity("local:test", LOCAL_SESSION, roles=("Reader",), tenant_id=local_account.TENANT)
    shared = Identity("shared-token", API_TOKEN, roles=("Admin",))

    class IdentityService:
        entra_enabled = False

        def authenticate(self, token):
            return {"test-cookie": local, "test-shared": shared}.get(token)

    app = FastAPI()
    install_guard(
        app, IdentityService(), public_paths=frozenset(), is_public_ui_request=lambda _: False
    )

    @app.api_route("/who", methods=["GET", "POST"])
    def who():
        return {"principal": current_identity().principal}

    with TestClient(app, base_url="http://localhost:8765", client=("127.0.0.1", 1234)) as client:
        client.cookies.set("pheasant_local_session", "test-cookie")
        headers = {"Authorization": "Bearer test-shared"}
        assert client.get("/who", headers=headers).json()["principal"] == "local:test"
        assert client.post("/who", headers=headers).status_code == 403
        headers["Origin"] = "http://localhost:8765"
        assert client.post("/who", headers=headers).json()["principal"] == "local:test"
