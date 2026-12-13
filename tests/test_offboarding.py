"""Offboarding: disabled people, the directory's word, and short sessions.

Offline, on the fixtures `test_entra_identity.py` builds. What runs is the
real guard, identity service, offboarding service and both transports; the
two directory reads (SCIM ``/Users`` and Graph ``accountEnabled``) are fakes
handed in where the code takes them.

The rules under test: a disabled person is refused at every door at once and
every credential they held is revoked; enabling them lets them sign in again
and brings no revoked key back; nobody disables themself, and only an
operator admin disables an admin the deployment pinned; the identity provider
disables and restores its own rows and never an Admin's; a failed directory
read withdraws nobody; a session past its age or idle limit stops working,
and an Admin can only shorten those limits; a ``group:`` member of a team
space admits that group.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("cryptography")

from fastapi.testclient import TestClient  # noqa: E402

from pheasant.api.app import create_app  # noqa: E402
from pheasant.security import offboarding as directory  # noqa: E402
from pheasant.security.identity import Identity, bind_identity, reset_identity  # noqa: E402
from tests.test_delegated_access import OPERATOR, _oid, _operator, _role, _token  # noqa: E402
from tests.test_entra_identity import BASE, TENANT, Tenant, _config  # noqa: E402


@pytest.fixture
def tenant(monkeypatch: pytest.MonkeyPatch) -> Tenant:
    from pheasant.security import entra

    fake = Tenant()
    monkeypatch.setattr(entra, "_http_json", fake.http)
    return fake


@pytest.fixture
def region(tmp_path: Path, tenant: Tenant, monkeypatch: pytest.MonkeyPatch):
    from pheasant.services import offboarding as service

    monkeypatch.setenv("PHEASANT_API_TOKEN", "shared-admin")
    monkeypatch.setenv("PHEASANT_ENTRA_CLIENT_SECRET", "client-secret")
    service._forget_policy()
    config = _config(
        tmp_path,
        delegated_access=True,
        role_assignments={OPERATOR: "Admin"},
        session_hours=8,
        session_idle_minutes=60,
    )
    config.artifacts.index_on_save = False
    app = create_app(config, config_path=str(tmp_path / "pheasant.yaml"))
    with TestClient(app, base_url=BASE, follow_redirects=False) as client:
        yield app, client
    service._forget_policy()
    app.state.engine.close()


def _grant(client: TestClient, email: str, role: str) -> None:
    granted = client.post(
        "/access/grants", json={"email": email, "role": role}, headers=_operator_header()
    )
    assert granted.status_code == 200, granted.text


def _operator_header() -> dict[str, str]:
    return {"Authorization": "Bearer shared-admin"}


def _services(app):
    from pheasant.services import ServiceContext

    return ServiceContext(config=app.state.config, state=app.state.state, searcher=None)


# --- disabling and enabling a person -----------------------------------------


def test_a_disabled_person_is_refused_everywhere_and_their_keys_stay_revoked(region, tenant):
    _, client = region
    admin = _operator(tenant)
    _grant(client, "bob@example.com", "Contributor")
    bob = _token(tenant, "bob@example.com", 1)
    key = client.post("/auth/keys", json={"name": "ci"}, headers=bob).json()["key"]
    held = {"Authorization": f"Bearer {key}"}
    assert _role(client, bob) == _role(client, held) == "Contributor"

    disabled = client.post("/access/disabled", json={"person": "Bob@Example.com"}, headers=admin)
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["status"] == "disabled"
    assert disabled.json()["credentials_revoked"] >= 1
    assert client.get("/auth/me", headers=bob).status_code == 401
    assert client.get("/auth/me", headers=held).status_code == 401

    listed = client.get("/access/disabled", headers=admin).json()
    assert [(p["email"], p["source"]) for p in listed["people"]] == [("bob@example.com", "admin")]
    events = client.get("/audit", params={"action": "access.disabled"}, headers=admin).json()
    assert [e["entity_id"] for e in events["events"]] == ["bob@example.com"]

    enabled = client.delete("/access/disabled/bob@example.com", headers=admin)
    assert enabled.status_code == 200 and enabled.json()["status"] == "enabled"
    # They sign in again with their grant; the key revoked at the disable stays revoked,
    # including in the cache of resolutions this process held from before.
    assert _role(client, bob) == "Contributor"
    assert client.get("/auth/me", headers=held).status_code == 401
    assert client.get("/access/disabled", headers=admin).json()["people"] == []
    again = client.delete("/access/disabled/bob@example.com", headers=admin)
    assert again.status_code == 404


def test_a_disabled_person_cannot_sign_in(region, tenant):
    _, client = region
    _grant(client, "bob@example.com", "Reader")
    client.post("/access/disabled", json={"person": "bob@example.com"}, headers=_operator(tenant))
    login = client.get("/auth/login", params={"next": "/"})
    query = parse_qs(urlsplit(login.headers["location"]).query)
    tenant.next_id_token = tenant.sign(
        tenant.claims(
            nonce=query["nonce"][0], oid=_oid(1), preferred_username="bob@example.com", roles=[]
        )
    )
    refused = client.get("/auth/callback", params={"code": "c", "state": query["state"][0]})
    assert refused.status_code == 401
    assert "pheasant_session" not in refused.cookies


def test_nobody_disables_themself_and_a_pinned_admin_needs_the_operator(region, tenant):
    _, client = region
    _grant(client, "alma@example.com", "Admin")
    alma = _token(tenant, "alma@example.com", 5)
    own = client.post("/access/disabled", json={"person": "alma@example.com"}, headers=alma)
    assert own.status_code == 422 and "your own account" in own.json()["detail"]
    pinned = client.post("/access/disabled", json={"person": OPERATOR}, headers=alma)
    assert pinned.status_code == 403 and pinned.json()["code"] == "OPERATOR_REQUIRED"
    # A Contributor manages no security at all.
    _grant(client, "bob@example.com", "Contributor")
    bob = _token(tenant, "bob@example.com", 1)
    assert client.get("/access/disabled", headers=bob).status_code == 403
    # The operator can, and the pinned admin is then out too.
    done = client.post("/access/disabled", json={"person": OPERATOR}, headers=_operator_header())
    assert done.status_code == 200, done.text
    assert client.get("/auth/me", headers=_operator(tenant)).status_code == 401


def test_both_surfaces_answer_and_refuse_alike(region, tenant):
    from pheasant.mcp_server.access_tools import AccessTools
    from pheasant.services.errors import AccessGrantNotFound, InvalidRequest

    app, client = region

    class Tools(AccessTools):
        services = None

    tools = Tools()
    tools.services = _services(app)
    token = bind_identity(
        Identity(
            "op@host.example", "entra_token", roles=("Admin",), subject=OPERATOR, tenant_id=TENANT
        )
    )
    try:
        tools.offboarding("disable", person="carol@example.com")
        http = client.get("/access/disabled", headers=_operator_header()).json()
        mcp = tools.offboarding("list")
        assert [p["key"] for p in mcp["people"]] == [p["key"] for p in http["people"]]
        assert mcp["sessions"] == http["sessions"]
        with pytest.raises(AccessGrantNotFound) as missing:
            tools.offboarding("enable", person="nobody@example.com")
        refused = client.delete("/access/disabled/nobody@example.com", headers=_operator_header())
        assert refused.json()["detail"] == str(missing.value)
        with pytest.raises(InvalidRequest):
            tools.offboarding("disable")
    finally:
        reset_identity(token)


# --- the directory's word ----------------------------------------------------


def test_the_directory_sync_disables_the_inactive_and_restores_only_its_own(region, tenant):
    from pheasant.security import idp

    app, client = region
    config, state = app.state.config, app.state.state
    kb = config.knowledge_base_id
    config.security.idp.enabled = True
    config.security.idp.base_url = "https://scim.example/scim/v2"
    users = {"bob@example.com": False, "carol@example.com": True, "dave@example.com": False}
    _grant(client, "bob@example.com", "Reader")
    # An Admin disabled dave by hand; the directory saying "active" must not undo it.
    client.post("/access/disabled", json={"person": "dave@example.com"}, headers=_operator(tenant))

    def sync():
        return idp.run_idp_sync(
            config, state, fetch=lambda *_: {}, fetch_users=lambda *_: dict(users)
        )

    assert sync()["accounts"] == {"disabled": 1, "restored": 0}
    assert client.get("/auth/me", headers=_token(tenant, "bob@example.com", 1)).status_code == 401
    rows = {p["email"]: p["source"] for p in directory.withdrawn(state, kb)}
    assert rows == {"bob@example.com": "directory", "dave@example.com": "admin"}
    assert sync()["accounts"] == {"disabled": 0, "restored": 0}  # idempotent

    users.update({"bob@example.com": True, "dave@example.com": True})
    assert sync()["accounts"] == {"disabled": 0, "restored": 1}
    assert _role(client, _token(tenant, "bob@example.com", 1)) == "Reader"
    assert [p["email"] for p in directory.withdrawn(state, kb)] == ["dave@example.com"]

    config.security.idp.disable_inactive_users = False
    assert "accounts" not in sync()


def test_a_scim_user_with_no_active_attribute_counts_as_active(monkeypatch):
    from pheasant.security import idp

    page = {
        "totalResults": 2,
        "Resources": [
            {"userName": "Bob@Example.com"},
            {"userName": "eve@example.com", "active": False},
        ],
    }
    monkeypatch.setattr(idp, "_http_get_json", lambda url, token: page)
    assert idp.fetch_scim_users("https://scim.example", None) == {
        "bob@example.com": True,
        "eve@example.com": False,
    }


def test_the_account_check_follows_entra_and_withdraws_nobody_on_a_failure(region, tenant):
    app, client = region
    config, state = app.state.config, app.state.state
    kb = config.knowledge_base_id
    _grant(client, "bob@example.com", "Reader")
    bob = _token(tenant, "bob@example.com", 1)
    assert client.post("/auth/keys", json={"name": "laptop"}, headers=bob).status_code == 200

    # Off by default: nothing runs.
    assert directory.run_account_check(config, state, lookup=lambda _: False) is None
    config.security.entra.account_check_minutes = 30

    def broken(_subject):
        raise PermissionError("Graph refused: User.Read.All not granted")

    failed = directory.run_account_check(config, state, lookup=broken, force=True)
    assert "User.Read.All" in failed["error"]
    assert directory.withdrawn(state, kb) == []

    enabled = {_oid(1): False}
    checked = directory.run_account_check(config, state, lookup=enabled.get, force=True)
    assert checked == {"checked": 1, "disabled": 1, "restored": 0}
    assert client.get("/auth/me", headers=bob).status_code == 401
    # Not due again until its interval has passed.
    assert directory.run_account_check(config, state, lookup=enabled.get) is None

    enabled[_oid(1)] = True
    restored = directory.run_account_check(config, state, lookup=enabled.get, force=True)
    assert restored["restored"] == 1
    assert _role(client, bob) == "Reader"


# --- session limits ----------------------------------------------------------


def _session_row(state, credential: str) -> str:
    from pheasant.persistence import auth_tokens

    record = auth_tokens.lookup(state, credential, kinds=("session",))
    assert record is not None
    return record["id"]


def _age(state, token_id: str, *, created: timedelta, used: timedelta | None = None) -> None:
    now = datetime.now(UTC)
    state.execute(
        "UPDATE auth_tokens SET created_at=?, last_used_at=? WHERE id=?",
        (
            (now - created).isoformat(),
            (now - used).isoformat() if used is not None else None,
            token_id,
        ),
    )
    state.conn.commit()


def test_a_session_stops_past_its_age_or_idle_limit(region, tenant):
    app, client = region
    identity_service, state = app.state.identity, app.state.state
    _grant(client, "bob@example.com", "Reader")
    person = Identity(
        "bob@example.com", "entra_sso", subject=_oid(1), tenant_id=TENANT, roles=("Reader",)
    )
    session = identity_service.issue_session(person)
    token_id = _session_row(state, session)
    held = {"Authorization": f"Bearer {session}"}
    assert _role(client, held) == "Reader"

    for created, used, live in (
        (timedelta(hours=7), timedelta(minutes=5), True),
        (timedelta(hours=9), timedelta(minutes=5), False),  # past the 8-hour age
        (timedelta(hours=2), timedelta(minutes=61), False),  # idle past 60 minutes
        (timedelta(minutes=30), None, True),  # never used: idle counts from sign-in
    ):
        _age(state, token_id, created=created, used=used)
        identity_service.forget()
        assert (_role(client, held) == "Reader") is live, (created, used)


def test_an_admin_can_only_shorten_the_session_limits(region, tenant):
    from pheasant.services import offboarding as service

    app, client = region
    admin = _operator(tenant)
    policy = client.get("/access/sessions", headers=admin).json()
    assert policy["session_hours"] == 8 and policy["session_idle_minutes"] == 60
    assert policy["ceiling"] == {"session_hours": 8, "session_idle_minutes": 60}

    longer = client.put("/access/sessions", json={"session_hours": 24}, headers=admin)
    assert longer.status_code == 422 and "1 to 8" in longer.json()["detail"]
    idle = client.put("/access/sessions", json={"session_idle_minutes": 5}, headers=admin)
    assert idle.status_code == 422

    shorter = client.put(
        "/access/sessions", json={"session_hours": 2, "session_idle_minutes": 15}, headers=admin
    )
    assert shorter.status_code == 200, shorter.text
    assert (shorter.json()["session_hours"], shorter.json()["session_idle_minutes"]) == (2, 15)
    events = client.get("/audit", params={"action": "access.sessions_changed"}, headers=admin)
    assert events.json()["events"]

    # A session issued now lasts the shorter time, and one issued earlier stops at it.
    state = app.state.state
    person = Identity("op@host.example", "entra_sso", subject=OPERATOR, tenant_id=TENANT)
    session = app.state.identity.issue_session(person)
    from pheasant.persistence import auth_tokens

    record = auth_tokens.lookup(state, session, kinds=("session",))
    lifetime = datetime.fromisoformat(record["expires_at"]) - datetime.fromisoformat(
        record["created_at"]
    )
    assert timedelta(hours=1, minutes=59) < lifetime <= timedelta(hours=2)
    _age(state, record["id"], created=timedelta(hours=3), used=timedelta(minutes=1))
    app.state.identity.forget()
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {session}"}).status_code == 401

    # Zero returns a limit to the configuration's.
    reset = client.put(
        "/access/sessions", json={"session_hours": 0, "session_idle_minutes": 0}, headers=admin
    )
    assert (reset.json()["session_hours"], reset.json()["session_idle_minutes"]) == (8, 60)
    service._forget_policy()


# --- groups in a team space --------------------------------------------------


def test_a_group_member_admits_the_whole_group(region, tenant):
    from pheasant.services import kb_members, kb_scope
    from pheasant.services import knowledge_bases as kb_service

    app, _ = region
    context = _services(app)
    context.config.security.groups = {"dana@example.com": ["Sales"]}
    token = bind_identity(
        Identity(
            "op@host.example", "entra_token", roles=("Admin",), subject=OPERATOR, tenant_id=TENANT
        )
    )
    try:
        kb_service.create(
            context, kb_service.CreateRequest(name="team-space", visibility="members")
        )
        kb_members.add_member(context, "team-space", "group:Sales")
        members = kb_members.list_members(context, "team-space")["members"]
        assert {(m["member"], m["kind"]) for m in members} >= {("group:sales", "group")}
    finally:
        reset_identity(token)
    row = kb_scope.lifecycle_row(context.state, "team-space")
    for who, sees in (("dana@example.com", True), ("eve@example.com", False)):
        token = bind_identity(Identity(who, "entra_token", roles=("Reader",)))
        try:
            assert kb_scope.visible(row, context.state, context.config) is sees, who
            # Without the configuration nothing can say who is in a group.
            assert kb_scope.visible(row, context.state) is False, who
        finally:
            reset_identity(token)
