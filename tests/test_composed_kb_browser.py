import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.api.local_account_routes import COOKIE
from pheasant.security import entra
from pheasant.services import kb_scope, local_account
from tests.conftest import seed_source
from tests.fake_realtime import free_port, serve, stop
from tests.test_composed_kb_reads import BASE, PASSWORD, SHARED, Region, _config, _doc
from tests.test_entra_identity import Tenant as FakeIssuer

DIST = Path(
    os.environ.get("PHEASANT_UI_DIST") or Path(__file__).resolve().parents[1] / "ui" / "dist"
)
SIGN_INS = ("local", "shared", "entra")
WAIT = 30000


def _region(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Region:
    issuer = FakeIssuer()
    monkeypatch.setattr(entra, "_http_json", issuer.http)
    monkeypatch.setenv("PHEASANT_API_TOKEN", SHARED)
    monkeypatch.setenv("PHEASANT_ENTRA_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("PHEASANT_FLUID_PILOT", "1")
    monkeypatch.setenv("PHEASANT_LOCAL_ACCOUNTS", "1")
    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    app = create_app(_config(tmp_path), config_path=str(tmp_path / "pheasant.yaml"))
    client = TestClient(app, base_url=BASE, follow_redirects=False, client=("127.0.0.1", 4321))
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
    login = client.post("/auth/local/login", headers={"Origin": BASE}, json={"password": PASSWORD})
    assert login.status_code in (200, 204), login.text
    found.local_session = client.cookies.get(COOKIE)
    assert found.local_session
    client.cookies.clear()
    return found


def _sign_in(context: Any, who: str, region: Region, url: str, name: str) -> None:
    context.add_init_script(f"localStorage.setItem('pheasant.knowledge-base', '{name}')")
    if who == "local":
        context.add_cookies([{"name": COOKIE, "value": region.local_session, "url": url}])
        return
    if who == "shared":
        token = SHARED
    else:
        token = region.issuer.sign(region.issuer.claims(roles=["Contributor"]))
    context.add_init_script(f"sessionStorage.setItem('pheasant.api.token', '{token}')")


def _check_sources(page: Any, url: str, name: str, manages: bool, sync_api: Any) -> None:
    page.goto(f"{url}/sources")
    panel = page.locator("section.composed-from")
    sync_api.expect(panel).to_be_visible(timeout=WAIT)
    sync_api.expect(panel.get_by_role("heading", name="Composed from")).to_be_visible()
    sync_api.expect(panel).to_contain_text("engineering")
    sync_api.expect(panel).to_contain_text("delivery")
    sync_api.expect(panel.get_by_role("link", name="Open in Builder")).to_have_attribute(
        "href", f"/builder?built={name}"
    )
    sync_api.expect(page.get_by_role("button", name="Advanced…")).to_be_visible(visible=manages)
    sync_api.expect(page.locator(".quick-add-inline")).to_be_visible(visible=manages)
    sync_api.expect(page.locator(".source-name-cell", has_text="engineering~docs")).to_be_visible()
    sync_api.expect(page.get_by_text("waiting for the knowledge base")).to_have_count(0)


def _ask(page: Any, question: str, expected: str, sync_api: Any) -> None:
    box = page.get_by_role("textbox", name="Ask a question")
    box.wait_for(timeout=WAIT)
    box.fill(question)
    box.press("Enter")
    sync_api.expect(page.get_by_text(expected, exact=False).last).to_be_visible(timeout=WAIT)


def _check_kept_here(page: Any, url: str, name: str, sync_api: Any) -> None:
    _ask(page, "what does engineeringnote1 say about scanner firmware?", "engineering-1", sync_api)
    page.get_by_role("button", name="Save as report").last.click()
    sync_api.expect(page.get_by_text(f"Report saved to {name}~artifacts")).to_be_visible(
        timeout=WAIT
    )
    page.goto(f"{url}/sources")
    rows = page.locator("tr")
    page.get_by_label("Choose files to upload").set_input_files(
        {"name": "notes.md", "mimeType": "text/markdown", "buffer": b"# Notes\n\nquokka"}
    )
    own = rows.filter(has=page.locator(".source-name-cell", has_text=f"{name}~uploads"))
    sync_api.expect(own).to_be_visible(timeout=WAIT)
    own.get_by_role("button", name=f"More for {name}~uploads").click()
    sync_api.expect(page.get_by_role("menuitem", name="Remove…")).to_be_visible()
    page.keyboard.press("Escape")
    rows.get_by_role("button", name="More for engineering~docs").click()
    sync_api.expect(page.get_by_role("menuitem", name="Browse files")).to_be_visible()
    sync_api.expect(page.get_by_role("menuitem", name="Remove…")).to_have_count(0)


def _check_graph(page: Any, url: str, sync_api: Any) -> None:
    with page.expect_response(
        lambda response: "/api/graph" in response.url and response.request.method == "GET",
        timeout=WAIT,
    ) as graph:
        page.goto(f"{url}/graph")
    assert graph.value.ok, graph.value.text()
    sync_api.expect(page.get_by_text("waiting for the knowledge base", exact=False)).to_have_count(
        0
    )
    sync_api.expect(page.get_by_text("Waiting for the knowledge base", exact=False)).to_have_count(
        0
    )


def test_a_refused_overview_shows_the_server_error_and_stops_polling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    required = os.environ.get("PHEASANT_REQUIRE_BROWSER") == "1"
    if not (DIST / "index.html").is_file():
        (pytest.fail if required else pytest.skip)("Build the web UI before running browser tests")
    if required:
        from playwright import sync_api
    else:
        sync_api = pytest.importorskip("playwright.sync_api")

    port = free_port()
    monkeypatch.setenv("PHEASANT_LOCAL_ORIGINS", f"{BASE},http://127.0.0.1:{port}")
    region = _region(tmp_path, monkeypatch)
    name = "launch-refused"
    assert region.compose("shared", name).status_code == 200
    server, thread, url = serve(region.app, port)
    refusal = "The overview refused this request."
    requests: list[str] = []

    def refuse(route: Any) -> None:
        requests.append(route.request.url)
        route.fulfill(
            status=422, content_type="application/json", body=json.dumps({"detail": refusal})
        )

    try:
        with sync_api.sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except sync_api.Error as exc:
                (pytest.fail if required else pytest.skip)(f"Chromium unavailable: {exc}")
            try:
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                _sign_in(context, "shared", region, url, name)
                context.route("**/api/overview", refuse)
                page = context.new_page()
                page.goto(f"{url}/")
                sync_api.expect(page.get_by_text(refusal).first).to_be_visible(timeout=WAIT)
                sync_api.expect(
                    page.get_by_text("waiting for the knowledge base", exact=False)
                ).to_have_count(0)
                sync_api.expect(
                    page.get_by_text("Waiting for the knowledge base", exact=False)
                ).to_have_count(0)
                settled = len(requests)
                page.wait_for_timeout(4000)
                assert len(requests) == settled, requests
            finally:
                browser.close()
    finally:
        stop(server, thread)
        region.app.state.engine.close()


@pytest.mark.parametrize("who", SIGN_INS)
def test_a_composed_kb_opens_answers_searches_and_draws_under_each_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, who: str
) -> None:
    required = os.environ.get("PHEASANT_REQUIRE_BROWSER") == "1"
    if not (DIST / "index.html").is_file():
        (pytest.fail if required else pytest.skip)("Build the web UI before running browser tests")
    if required:
        from playwright import sync_api
    else:
        sync_api = pytest.importorskip("playwright.sync_api")

    port = free_port()
    monkeypatch.setenv("PHEASANT_LOCAL_ORIGINS", f"{BASE},http://127.0.0.1:{port}")
    region = _region(tmp_path, monkeypatch)
    name = f"launch-{who}"
    built = region.compose(who, name)
    assert built.status_code == 200, built.text
    server, thread, url = serve(region.app, port)
    try:
        with sync_api.sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except sync_api.Error as exc:
                (pytest.fail if required else pytest.skip)(f"Chromium unavailable: {exc}")
            try:
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                _sign_in(context, who, region, url, name)
                page = context.new_page()
                manages = who != "local"
                _check_sources(page, url, name, manages, sync_api)
                page.goto(f"{url}/")
                _ask(page, "what's part of this KB", "Composed from", sync_api)
                _ask(page, "@search engineeringnote1", "engineering-1", sync_api)
                if manages:
                    _check_kept_here(page, url, name, sync_api)
                _check_graph(page, url, sync_api)
            finally:
                browser.close()
    finally:
        stop(server, thread)
        region.app.state.engine.close()


def test_a_union_link_fills_an_empty_draft_and_never_overwrites_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    required = os.environ.get("PHEASANT_REQUIRE_BROWSER") == "1"
    if not (DIST / "index.html").is_file():
        (pytest.fail if required else pytest.skip)("Build the web UI before running browser tests")
    if required:
        from playwright import sync_api
    else:
        sync_api = pytest.importorskip("playwright.sync_api")

    port = free_port()
    monkeypatch.setenv("PHEASANT_LOCAL_ORIGINS", f"{BASE},http://127.0.0.1:{port}")
    region = _region(tmp_path, monkeypatch)
    server, thread, url = serve(region.app, port)
    try:
        with sync_api.sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except sync_api.Error as exc:
                (pytest.fail if required else pytest.skip)(f"Chromium unavailable: {exc}")
            try:
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                _sign_in(context, "shared", region, url, "")
                page = context.new_page()
                expect = sync_api.expect
                draft = page.locator("[data-model='~new']")
                page.goto(f"{url}/builder?union=engineering,not-mine")
                expect(draft).to_contain_text("2 files", timeout=WAIT)
                expect(page.get_by_text("so they were left out")).to_be_visible()
                expect(page.get_by_text("not-mine")).to_have_count(0)
                page.wait_for_url(f"{url}/builder?new=1")
                page.wait_for_timeout(1500)

                page.goto(f"{url}/builder?union=delivery")
                expect(draft.locator(".kb-card__row")).to_have_count(2, timeout=WAIT)
                expect(draft).to_contain_text("4 files")
            finally:
                browser.close()
    finally:
        stop(server, thread)
        region.app.state.engine.close()
