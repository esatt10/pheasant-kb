# ruff: noqa: F811
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("pheasant_capture")

from fastapi.testclient import TestClient  # noqa: E402
from pheasant_capture import service  # noqa: E402

from pheasant.api.app import create_app  # noqa: E402
from pheasant.config.content_guard import ContentGuardSettings  # noqa: E402
from pheasant.config.identity import PINNED_CHROMIUM_EXTENSION_ID  # noqa: E402
from tests.test_entra_identity import (  # noqa: E402
    BASE,
    SHARED,
    Tenant,
    _bearer,
    _complete_entra,
    _config,
    _pkce,
)
from tests.test_entra_identity import tenant as tenant  # noqa: E402, F401

EXTENSION = PINNED_CHROMIUM_EXTENSION_ID
REDIRECT = f"https://{EXTENSION}.chromiumapp.org/"
AWS_KEY = "AK" + "IA" + "Q3EGRZ7NXH5W2MPL"
PAGE = (
    "<html><body><nav>Menu</nav><article><h1>Quokka habits</h1>"
    "<p>The quokka forages for leaves at dusk on Rottnest.</p>"
    "<form><input value='hunter2'><textarea>my secret draft</textarea></form>"
    "<div contenteditable='true'>typed private words</div></article></body></html>"
)


def _region(tmp_path: Path, monkeypatch, **extra: Any):
    monkeypatch.setenv("PHEASANT_API_TOKEN", SHARED)
    monkeypatch.setenv("PHEASANT_ENTRA_CLIENT_SECRET", "client-secret")
    config = _config(tmp_path)
    config.artifacts.index_on_save = False
    if "limit_gb" in extra:
        config.storage.knowledge_base_limit_gb = extra["limit_gb"]
    if "guard" in extra:
        config.security.content_guard = ContentGuardSettings(**extra["guard"])
    return create_app(config, config_path=str(tmp_path / "pheasant.yaml"))


@pytest.fixture
def client(tmp_path, tenant, monkeypatch):
    app = _region(tmp_path, monkeypatch)
    with TestClient(app, base_url=BASE, follow_redirects=False) as test_client:
        yield test_client
    app.state.engine.close()


def _sign_in(client: TestClient, tenant: Tenant) -> dict[str, str]:
    verifier, challenge = _pkce()
    started = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": EXTENSION,
            "redirect_uri": REDIRECT,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "s",
            "scope": "pheasant",
        },
    )
    consent = _complete_entra(client, tenant, started.headers["location"], roles=["Contributor"])
    request = parse_qs(urlsplit(consent.headers["location"]).query)["request"][0]
    approved = client.post("/auth/consent", data={"request": request, "decision": "allow"})
    code = parse_qs(urlsplit(approved.headers["location"]).query)["code"][0]
    tokens = client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": EXTENSION,
            "code_verifier": verifier,
            "redirect_uri": REDIRECT,
        },
    ).json()
    return {
        **_bearer(tokens["access_token"]),
        "X-Pheasant-Extension": EXTENSION,
        "X-Pheasant-Extension-Protocol": "1",
    }


def _wait(client: TestClient, headers: dict, visibility: dict) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        answer = client.get(
            "/visibility/wait",
            params={"token": visibility["token"], "timeout_seconds": 10},
            headers=headers,
        )
        assert answer.status_code == 200, answer.text
        if answer.json()["visible"]:
            return
    raise AssertionError("capture never became visible")


def test_capture_end_to_end_with_the_extension_sign_in(client, tenant) -> None:
    person = _sign_in(client, tenant)
    me = client.get("/auth/me", headers=person).json()
    assert me["auth_method"] == "extension_oauth"
    body = {
        "url": "https://example.org/quokka?utm_source=x#top",
        "title": "Quokka habits",
        "html": PAGE,
        "note": "for the island trip",
        "highlights": [{"exact": "forages for leaves at dusk", "note": "timing"}],
    }
    first = client.post("/captures", json=body, headers=person)
    assert first.status_code == 200, first.text
    saved = first.json()
    assert saved["origin"] == "capture" and saved["version"] == 1
    assert saved["path"].startswith("captures/example.org/")
    assert saved["receipt"]["disposition"] in ("accepted", "indexed")
    _wait(client, person, saved["visibility"])

    again = client.post("/captures", json=body, headers=person).json()
    assert again["receipt"]["receipt_id"] == saved["receipt"]["receipt_id"]
    assert again["duplicate"] is True and again["version"] == 1

    edited = client.post(
        "/captures",
        json={**body, "url": "https://EXAMPLE.org/quokka/", "note": "v2"},
        headers=person,
    ).json()
    assert edited["capture_id"] == saved["capture_id"] and edited["version"] == 2
    assert edited["path"] == saved["path"]
    assert edited["receipt"]["receipt_id"] == saved["receipt"]["receipt_id"]
    assert edited.get("sync"), edited
    _wait(client, person, edited["visibility"])

    found = client.post("/search", json={"query": "quokka forages dusk"}, headers=person)
    assert found.status_code == 200, found.text
    hits = [
        h
        for h in found.json()["results"]
        if str(h.get("relative_path") or h.get("path") or "") == saved["path"]
    ]
    assert hits, found.json()["results"]
    held = client.get(f"/captures/{saved['capture_id']}", headers=person).json()
    assert [v["version"] for v in held["versions"]] == [1, 2]
    assert held["highlight_items"][0]["exact"] == "forages for leaves at dusk"
    text = client.get(
        "/documents/content",
        params={"source": saved["source"], "path": saved["path"]},
        headers=person,
    )
    assert text.status_code == 200, text.text
    content = str(text.json())
    assert 'origin: "capture"' in content and "quokka forages" in content.lower()
    for leaked in ("hunter2", "my secret draft", "typed private words"):
        assert leaked not in content
    rows = client.app.state.state.rows(
        "SELECT COUNT(*) AS n FROM artifacts WHERE source_id=?", (saved["source"],)
    )
    assert int(rows[0]["n"]) == 1


def test_added_pages_need_only_url_and_page_and_delete_archives(client, tenant) -> None:
    person = _sign_in(client, tenant)
    added = client.post(
        "/captures",
        json={
            "url": "https://docs.example.com/a",
            "markdown": "# A\n\nPangolin.",
            "origin": "added",
        },
        headers=person,
    )
    assert added.status_code == 200, added.text
    item = added.json()
    assert item["path"].startswith("added/") and item["knowledge_base"] == "kb"
    listed = client.get("/captures", params={"origin": "added"}, headers=person).json()
    assert [c["capture_id"] for c in listed["captures"]] == [item["capture_id"]]
    assert (
        client.get("/captures", params={"origin": "capture"}, headers=person).json()["count"] == 0
    )
    found = client.get(
        "/captures", params={"url": "https://docs.example.com/a/"}, headers=person
    ).json()
    assert found["count"] == 1
    gone = client.delete(f"/captures/{item['capture_id']}", headers=person)
    assert gone.status_code == 200, gone.text
    assert gone.json()["archive"]["documents_total"] == 1
    assert client.get("/captures", headers=person).json()["count"] == 0
    assert client.get(f"/captures/{item['capture_id']}", headers=person).status_code == 404


def test_refusals_are_exact(client, tenant) -> None:
    person = _sign_in(client, tenant)
    bad = client.post("/captures", json={"url": "ftp://x", "text": "y"}, headers=person)
    assert bad.status_code == 422 and "http or https" in bad.json()["detail"]
    empty = client.post("/captures", json={"url": "https://x.example"}, headers=person)
    assert empty.status_code == 422
    assert (
        client.post(
            "/captures", json={"url": "https://x", "text": "y"}, headers=_bearer(SHARED)
        ).status_code
        == 401
    )


def test_a_full_knowledge_base_is_507(tmp_path, tenant, monkeypatch) -> None:
    app = _region(tmp_path, monkeypatch, limit_gb=1e-12)
    with TestClient(app, base_url=BASE, follow_redirects=False) as client:
        person = _sign_in(client, tenant)
        from pheasant.services import size_guard

        monkeypatch.setattr(
            size_guard.size_limit,
            "reached",
            lambda *_a: {"indexed_bytes": 4096, "limit_gb": 1e-12},
        )
        full = client.post(
            "/captures", json={"url": "https://a.example", "text": "hi"}, headers=person
        )
        assert full.status_code == 507, full.text
        assert full.json()["code"] == "KNOWLEDGE_BASE_FULL"
    app.state.engine.close()


def test_the_guard_refusal_names_its_detectors(tmp_path, tenant, monkeypatch) -> None:
    app = _region(tmp_path, monkeypatch, guard={"enabled": True, "actions": {"secrets": "block"}})
    with TestClient(app, base_url=BASE, follow_redirects=False) as client:
        person = _sign_in(client, tenant)
        refused = client.post(
            "/captures",
            json={"url": "https://leak.example", "text": f"key {AWS_KEY}"},
            headers=person,
        )
        assert refused.status_code == 403, refused.text
        assert refused.json()["code"] == "CONTENT_GUARD_BLOCKED"
        assert "aws_access_key" in refused.json()["detectors"]
        assert AWS_KEY not in refused.text
        telemetry = service.telemetry(SimpleNamespace(state=client.app.state.state), 1)
        assert telemetry["failures"] >= 1
    app.state.engine.close()


def test_form_fields_and_editable_regions_are_stripped() -> None:
    cleaned = service.clean_html(PAGE)
    for leaked in ("hunter2", "my secret draft", "typed private words", "<form"):
        assert leaked not in cleaned
    assert "forages for leaves" in cleaned
    assert service.normalize_url("HTTPS://Ex.org:443/a/?b=2&utm_medium=x&a=1#f") == (
        "https://ex.org/a?a=1&b=2"
    )
