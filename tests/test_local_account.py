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


def test_local_allowlist_still_requires_membership_and_supports_union(loaded_config, monkeypatch):
    import json

    from pheasant.security.identity import LOCAL_SESSION, Identity, bind_identity, reset_identity
    from pheasant.services import ServiceContext, fluid, kb_scope
    from pheasant.services.identity import IdentityService
    from tests.conftest import seed_source

    monkeypatch.setenv("PHEASANT_LOCAL_ACCOUNTS", "1")
    state = StateStore()
    stamp = datetime.now(UTC).isoformat()
    principal = "local:example-subject"
    state.set_fingerprint(
        local_account.SCOPE,
        json.dumps({"subject": "example-subject", "allowed_kbs": ["first", "second"]}),
        stamp,
    )
    try:
        for kb in ("first", "second"):
            source = f"{kb}~docs"
            seed_source(state, source, kb)
            state.execute(
                "INSERT INTO knowledge_base_lifecycle(kb_id,kind,status,visibility,owner,"
                "created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (kb, "pooled", "active", "members", "other", stamp, stamp),
            )
            state.execute(
                "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256)"
                " VALUES(?,?,?,?,?,?)",
                (f"doc-{kb}", source, "document", "a.md", "a.md", kb),
            )
        identity = Identity(
            principal, LOCAL_SESSION, roles=("Reader",), tenant_id=local_account.TENANT
        )
        token = bind_identity(identity)
        try:
            context = ServiceContext(config=loaded_config, state=state, searcher=None)
            assert not kb_scope.visible(
                {"kb_id": "outside", "visibility": "public"}, state, loaded_config
            )
            with pytest.raises(ValueError):
                context.knowledge_base("first")
            for kb in ("first", "second"):
                state.execute(
                    "INSERT INTO access_grants(id,kb_id,kind,tenant_id,email,granted_by,"
                    "granted_at,updated_at)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    (kb, kb, "member", "", principal, "operator", stamp, stamp),
                )
            kb_scope.invalidate()
            service, actor = fluid.from_context(context)
            operation = service.plan_union(actor, "joined", ["first", "second"], 0, "test")
            preview = service.preview(actor, operation)
            service.apply(actor, operation, preview["token"])
            docs = service.explain(actor, "joined")["documents"]["joined"]
            assert {doc["origin"] for doc in docs} == {"first", "second"}
            assert identity.as_dict()["principal"] == principal
            state.execute(
                "INSERT INTO auth_tokens(id,kind,secret_hash,principal,subject,roles_json,"
                "data_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (
                    "session",
                    "local_session",
                    hashlib.sha256(b"test-only").hexdigest(),
                    principal,
                    "example-subject",
                    '["Reader"]',
                    json.dumps({"tenant_id": local_account.TENANT}),
                    stamp,
                ),
            )
            identities = IdentityService(loaded_config, state)
            assert identities.authenticate("pht_session_test-only") is not None
            local_account.replace_allowed_kbs(state, ["first"])
            assert local_account.allowed_kbs(state) == {"first"}
            assert state.rows("SELECT revoked_at FROM auth_tokens WHERE id='session'")[0][
                "revoked_at"
            ]
            assert identities.authenticate("pht_session_test-only") is None
            with pytest.raises(ValueError):
                context.knowledge_base("second")
        finally:
            reset_identity(token)
    finally:
        state.close()
