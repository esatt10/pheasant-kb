# ruff: noqa: F811
from __future__ import annotations

import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("cryptography")

from fastapi.testclient import TestClient  # noqa: E402

from pheasant.config.identity import (  # noqa: E402
    PINNED_CHROMIUM_EXTENSION_ID,
    PINNED_FIREFOX_EXTENSION_ID,
)
from pheasant.config.schema import PheasantConfig  # noqa: E402
from pheasant.security import extension_clients  # noqa: E402
from pheasant.security.identity import Identity  # noqa: E402
from tests.test_entra_identity import (  # noqa: E402, F401
    SHARED,
    Tenant,
    _bearer,
    _complete_entra,
    _pkce,
    client,
    tenant,
)

EXTENSION = PINNED_CHROMIUM_EXTENSION_ID
REDIRECT = f"https://{EXTENSION}.chromiumapp.org/"


def _sign_in(client: TestClient, tenant: Tenant) -> dict:
    verifier, challenge = _pkce()
    started = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": EXTENSION,
            "redirect_uri": REDIRECT,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "ext-state",
            "scope": "pheasant",
        },
    )
    assert started.status_code == 302, started.text
    consent = _complete_entra(client, tenant, started.headers["location"])
    request = parse_qs(urlsplit(consent.headers["location"]).query)["request"][0]
    approved = client.post("/auth/consent", data={"request": request, "decision": "allow"})
    back = urlsplit(approved.headers["location"])
    assert f"{back.scheme}://{back.netloc}{back.path}" == REDIRECT
    code = parse_qs(back.query)["code"][0]
    tokens = client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": EXTENSION,
            "code_verifier": verifier,
            "redirect_uri": REDIRECT,
        },
    )
    assert tokens.status_code == 200, tokens.text
    return tokens.json()


def _ext(token: str, **headers: str) -> dict[str, str]:
    return {**_bearer(token), **headers}


def test_the_extension_signs_in_with_pkce_and_is_a_person(client, tenant) -> None:
    pair = _sign_in(client, tenant)
    me = client.get("/auth/me", headers=_bearer(pair["access_token"])).json()
    assert (me["principal"], me["auth_method"], me["person"]) == (
        "alice@example.com",
        "extension_oauth",
        True,
    )
    held = _ext(pair["access_token"], **{"X-Pheasant-Extension": EXTENSION})
    assert client.get("/captures", headers=held).status_code in (200, 404)


def test_a_token_presented_by_another_extension_is_refused(client, tenant) -> None:
    pair = _sign_in(client, tenant)
    other = "a" * 32
    named = client.get(
        "/auth/me", headers=_ext(pair["access_token"], **{"X-Pheasant-Extension": other})
    )
    assert named.status_code == 401
    origin = client.get(
        "/captures", headers=_ext(pair["access_token"], Origin=f"chrome-extension://{other}")
    )
    assert origin.status_code == 401
    stale = client.get(
        "/captures",
        headers=_ext(pair["access_token"], **{"X-Pheasant-Extension-Protocol": "2"}),
    )
    assert stale.status_code == 401 and "protocol 1" in stale.json()["detail"]


def test_the_code_and_refresh_token_are_bound_to_the_extension_client(client, tenant) -> None:
    pair = _sign_in(client, tenant)
    stolen = client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": pair["refresh_token"],
            "client_id": "someone-else",
        },
    )
    assert stolen.status_code in (400, 401)
    renewed = client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": pair["refresh_token"],
            "client_id": EXTENSION,
        },
    )
    assert renewed.status_code == 200, renewed.text
    me = client.get("/auth/me", headers=_bearer(renewed.json()["access_token"])).json()
    assert me["auth_method"] == "extension_oauth"


@pytest.mark.parametrize(
    "path", ["/captures", "/trail", "/trail/events", "/agent-searches", "/me/browser-jobs"]
)
def test_the_shared_token_is_refused_on_capture_routes(client, path) -> None:
    assert client.get(path, headers=_bearer(SHARED)).status_code == 401
    assert client.get("/auth/me", headers=_bearer(SHARED)).status_code == 200


def test_an_mcp_oauth_or_entra_person_may_use_capture_routes(client, tenant) -> None:
    token = tenant.sign(tenant.claims())
    assert client.get("/captures", headers=_bearer(token)).status_code in (200, 404)


@pytest.mark.parametrize(
    "path", ["/captures", "/trail", "/trail/settings", "/agent-searches", "/me/browser-jobs"]
)
def test_a_person_signed_in_to_the_web_app_may_use_capture_routes(client, tenant, path) -> None:
    started = client.get("/auth/login", params={"next": "/captures"})
    done = _complete_entra(client, tenant, started.headers["location"])
    session = done.headers["location"].split("pheasant_session=", 1)[1]
    me = client.get("/auth/me", headers=_bearer(session)).json()
    assert me["auth_method"] == "entra_sso"
    assert client.get(path, headers=_bearer(session)).status_code in (200, 404)


@pytest.mark.parametrize("method", ["entra_sso", "local_session"])
def test_web_app_sessions_pass_the_capture_guard(method) -> None:
    person = Identity(principal="alice@example.com", method=method)
    assert extension_clients.refusal(person, "/captures", {}) is None


@pytest.mark.parametrize(
    "method", ["api_token", "service_token", "managed_identity", "workplace_link"]
)
def test_credentials_that_are_not_a_direct_sign_in_stay_refused(method) -> None:
    caller = Identity(principal="caller", method=method)
    assert extension_clients.refusal(caller, "/captures", {})


def test_disabling_the_person_revokes_the_extension_at_once(client, tenant) -> None:
    pair = _sign_in(client, tenant)
    disabled = client.post(
        "/access/disabled", json={"person": "alice@example.com"}, headers=_bearer(SHARED)
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["credentials_revoked"] >= 2
    assert client.get("/auth/me", headers=_bearer(pair["access_token"])).status_code == 401
    renewed = client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": pair["refresh_token"],
            "client_id": EXTENSION,
        },
    )
    assert renewed.status_code in (400, 401)


def test_dynamic_registration_cannot_claim_an_extension_redirect_host(client) -> None:
    for redirect in (REDIRECT, "https://abc.extensions.allizom.org/"):
        refused = client.post(
            "/register",
            json={
                "client_name": "impostor",
                "redirect_uris": [redirect],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            },
        )
        assert refused.status_code == 400
        assert refused.json()["error"] == "invalid_redirect_uri"


def test_only_the_pinned_extension_origins_pass_cors(client) -> None:
    def preflight(origin: str):
        return client.options(
            "/token",
            headers={"Origin": origin, "Access-Control-Request-Method": "POST"},
        )

    allowed = preflight(f"chrome-extension://{EXTENSION}")
    assert allowed.headers.get("access-control-allow-origin") == f"chrome-extension://{EXTENSION}"
    moz = "moz-extension://12345678-1234-1234-1234-123456789abc"
    assert preflight(moz).headers.get("access-control-allow-origin") == moz
    for origin in (f"chrome-extension://{'b' * 32}", "https://evil.example"):
        assert preflight(origin).headers.get("access-control-allow-origin") is None


def test_the_redirect_uris_follow_each_browser() -> None:
    digest = hashlib.sha1(PINNED_FIREFOX_EXTENSION_ID.encode()).hexdigest()  # noqa: S324
    assert extension_clients.redirect_uri(PINNED_FIREFOX_EXTENSION_ID) == (
        f"https://{digest}.extensions.allizom.org/"
    )
    assert extension_clients.redirect_uri(EXTENSION) == REDIRECT
    settings = PheasantConfig().security.entra
    assert extension_clients.configured(settings) == (EXTENSION, PINNED_FIREFOX_EXTENSION_ID)
    settings.extension_clients = []
    assert extension_clients.origin_regex(settings) is None
    assert not extension_clients.is_extension_client(settings, EXTENSION)
