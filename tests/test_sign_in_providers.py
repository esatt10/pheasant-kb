from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("cryptography")

from fastapi.testclient import TestClient  # noqa: E402

from pheasant.api.app import create_app  # noqa: E402
from pheasant.config.identity import PERSONAL_MICROSOFT_TENANT  # noqa: E402
from pheasant.security import destinations, entra  # noqa: E402
from tests.test_entra_identity import BASE, Tenant, _config  # noqa: E402

GOOGLE = "https://accounts.google.com"
GOOGLE_CLIENT = "google-client"
MICROSOFT_CLIENT = "bbbbbbbb-cccc-dddd-eeee-ffffffffffff"
OPERATOR = "00000000-0000-0000-66f3-3332eca7ea81"
OUTLOOK = "op@outlook.com"
MICROSOFT = {
    "tenant_id": "consumers",
    "client_id": MICROSOFT_CLIENT,
    "client_secret_env": "TEST_MICROSOFT_SECRET",
    "role_assignments": {OPERATOR: "Admin"},
}


class Both(Tenant):
    def http(self, url: str, *, headers=None, data=None, timeout=10.0) -> dict[str, Any]:
        if url == f"{GOOGLE}/.well-known/openid-configuration":
            return {
                "issuer": GOOGLE,
                "authorization_endpoint": f"{GOOGLE}/authorize",
                "token_endpoint": f"{GOOGLE}/token",
                "jwks_uri": f"{GOOGLE}/keys",
            }
        if url == f"{GOOGLE}/keys":
            return self.jwks()
        if url == f"{GOOGLE}/token":
            self.token_requests.append(dict(data or {}))
            return {"id_token": self.next_id_token}
        return super().http(url, headers=headers, data=data, timeout=timeout)

    def person(self, email: str, subject: str, tenant: str, **more: Any) -> dict[str, Any]:
        google = tenant == GOOGLE
        return self.claims(
            iss=GOOGLE if google else f"{entra.LOGIN_HOST}/{tenant}/v2.0",
            tid="" if google else tenant,
            aud=GOOGLE_CLIENT if google else MICROSOFT_CLIENT,
            oid=subject,
            preferred_username=email,
            roles=[],
            **more,
        )


@pytest.fixture
def region(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    both = Both()
    monkeypatch.setattr(entra, "_http_json", both.http)
    monkeypatch.setattr(entra, "_DISCOVERY", {})
    monkeypatch.setenv("PHEASANT_API_TOKEN", "shared-admin")
    monkeypatch.setenv("PHEASANT_ENTRA_CLIENT_SECRET", "google-secret")
    monkeypatch.setenv("TEST_MICROSOFT_SECRET", "microsoft-secret")
    config = _config(
        tmp_path,
        tenant_id=GOOGLE,
        client_id=GOOGLE_CLIENT,
        delegated_access=True,
        other_providers=[MICROSOFT],
    )
    app = create_app(config, config_path=str(tmp_path / "pheasant.yaml"))
    with TestClient(app, base_url=BASE, follow_redirects=False) as client:
        yield client, both
    app.state.engine.close()


SHARED = {"Authorization": "Bearer shared-admin"}


def _finish(client: TestClient, both: Both, address: str, person: dict[str, Any]) -> Any:
    query = parse_qs(urlsplit(address).query)
    both.next_id_token = both.sign({**person, "nonce": query["nonce"][0]})
    return client.get("/auth/callback", params={"code": "c", "state": query["state"][0]})


def _sign_in(client: TestClient, both: Both, option: str, person: dict[str, Any]) -> Any:
    started = client.get("/auth/login", params={"org": option})
    return _finish(client, both, started.headers["location"], person)


def _session(answer: Any) -> dict[str, str]:
    assert answer.status_code == 302, answer.text
    return {
        "Authorization": "Bearer " + answer.headers["location"].split("pheasant_session=", 1)[1]
    }


def test_sign_in_offers_both_and_always_asks_which_account(region: Any) -> None:
    client, both = region
    said = client.get("/auth/config").json()
    assert [one["name"] for one in said["providers"]] == ["Google", "Microsoft"]
    asked = client.get("/auth/login")
    page = client.get(asked.headers["location"])
    assert re.findall(r'value="(\w+)" class="primary">([^<]+)<', page.text) == [
        ("google", "Sign in with Google"),
        ("microsoft", "Sign in with Microsoft"),
    ]
    assert "Organization domain" not in page.text
    held = parse_qs(urlsplit(asked.headers["location"]).query)["request"][0]
    picked = client.post("/auth/choose", data={"request": held, "org": "microsoft"})
    for address, host, client_id in (
        (picked.headers["location"], "login.microsoftonline.com", MICROSOFT_CLIENT),
        (
            client.get("/auth/login?org=google").headers["location"],
            "accounts.google.com",
            GOOGLE_CLIENT,
        ),
    ):
        query = parse_qs(urlsplit(address).query)
        assert urlsplit(address).hostname == host
        assert query["client_id"] == [client_id]
        assert query["prompt"] == ["select_account"]


def test_each_provider_redeems_with_its_own_secret_and_accepts_only_its_own_token(
    region: Any,
) -> None:
    client, both = region
    operator = both.person(OUTLOOK, OPERATOR, PERSONAL_MICROSOFT_TENANT)
    _session(_sign_in(client, both, "microsoft", operator))
    assert both.token_requests[-1]["client_secret"] == "microsoft-secret"
    assert both.token_requests[-1]["client_id"] == MICROSOFT_CLIENT
    crossed = _sign_in(client, both, "google", operator)
    assert crossed.status_code >= 400
    assert both.token_requests[-1]["client_secret"] == "google-secret"
    wrong_app = both.person(OUTLOOK, OPERATOR, PERSONAL_MICROSOFT_TENANT) | {"aud": GOOGLE_CLIENT}
    assert _sign_in(client, both, "microsoft", wrong_app).status_code >= 400


def test_only_the_pinned_microsoft_account_is_the_operator(region: Any) -> None:
    client, both = region
    operator = _session(
        _sign_in(
            client, both, "microsoft", both.person(OUTLOOK, OPERATOR, PERSONAL_MICROSOFT_TENANT)
        )
    )
    assert client.get("/auth/me", headers=operator).json()["role"] == "Admin"
    assert client.get("/models/prices", headers=operator).status_code == 200
    granted = client.post(
        "/access/grants", headers=SHARED, json={"email": "pat@gmail.com", "role": "Admin"}
    )
    assert granted.json()["grant"]["organization"] == "Google"
    pat = _session(_sign_in(client, both, "google", both.person("pat@gmail.com", "7", GOOGLE)))
    assert client.get("/auth/me", headers=pat).json()["role"] == "Admin"
    assert client.get("/models/prices", headers=pat).status_code == 403
    same_id = both.person("x@gmail.com", OPERATOR, GOOGLE)
    assert _sign_in(client, both, "google", same_id).status_code >= 400


def test_a_grant_is_for_one_provider_and_a_stranger_stays_out(region: Any) -> None:
    client, both = region
    stranger = both.person("anyone@outlook.com", "s-1", PERSONAL_MICROSOFT_TENANT)
    assert _sign_in(client, both, "microsoft", stranger).status_code >= 400
    granted = client.post(
        "/access/grants", headers=SHARED, json={"email": "sam@outlook.com", "role": "Reader"}
    ).json()
    assert granted["grant"]["organization"] == "Microsoft"
    impostor = both.person("sam@outlook.com", "9", GOOGLE)
    assert _sign_in(client, both, "google", impostor).status_code >= 400
    sam = both.person("sam@outlook.com", "s-2", PERSONAL_MICROSOFT_TENANT)
    who = _session(_sign_in(client, both, "microsoft", sam))
    assert client.get("/auth/me", headers=who).json()["role"] == "Reader"
    assert client.get("/sources", headers=who).status_code == 200
    named = client.post(
        "/access/grants",
        headers=SHARED,
        json={"email": "lee@example.com", "role": "Reader", "organization": "microsoft"},
    ).json()
    assert named["grant"]["tenant_id"] == PERSONAL_MICROSOFT_TENANT
    listed = client.get("/access", headers=SHARED).json()
    assert [one["id"] for one in listed["sign_in_options"]] == ["google", "microsoft"]
    assert listed["operator_admins"][0]["tenant_id"] == PERSONAL_MICROSOFT_TENANT


def test_another_provider_is_refused_unless_access_is_granted_by_name(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="delegated_access"):
        _config(tmp_path, other_providers=[MICROSOFT])
    with pytest.raises(ValueError, match="client_secret_env"):
        _config(tmp_path, delegated_access=True, other_providers=[{"tenant_id": "consumers"}])
    with pytest.raises(ValueError, match="twice"):
        _config(tmp_path, delegated_access=True, other_providers=[MICROSOFT, MICROSOFT])


def test_both_addresses_are_listed_as_outside_calls(tmp_path: Path) -> None:
    config = _config(tmp_path, tenant_id=GOOGLE, delegated_access=True, other_providers=[MICROSOFT])
    assert {one.host for one in destinations._identity(config)} == {
        "accounts.google.com",
        "login.microsoftonline.com",
    }
