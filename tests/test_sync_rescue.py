# ruff: noqa: F811
from __future__ import annotations

import io
import json
import threading
import time
import zipfile
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pheasant_capture")

from pheasant_capture import browser_pages, rescue  # noqa: E402

from pheasant.config.schema import PheasantConfig  # noqa: E402
from pheasant.security.identity import Identity, bind_identity, reset_identity  # noqa: E402
from pheasant.services.errors import ServiceError  # noqa: E402
from tests.test_private_visibility import region  # noqa: E402, F401

SIGN_IN = (
    b"<html><head><title>Sign in</title></head><body><form method='post'>"
    b"<input name='user'><input type='password' name='pw'><button>Sign in</button>"
    b"</form></body></html>"
)
SHELL = (
    b"<html><head><title>App</title></head><body><div id='root'></div>"
    b"<noscript>You need to enable JavaScript to run this app.</noscript>"
    b"<script src='/bundle.js'></script></body></html>"
)
OPEN = b"<html><body><article><p>An ordinary public page about otters.</p></article></body></html>"
SIGN_IN_PAGES = 8
SHELL_PAGES = 4


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/locked"):
            self.send_response(401)
            self.end_headers()
            return
        if self.path.startswith("/forbidden"):
            self.send_response(403)
            self.end_headers()
            return
        body = (
            SIGN_IN
            if self.path.startswith("/login")
            else SHELL
            if self.path.startswith("/app")
            else OPEN
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def site() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def _urls(base: str) -> dict[str, list[str]]:
    return {
        "signin": [f"{base}/login/{i}" for i in range(SIGN_IN_PAGES - 2)]
        + [f"{base}/locked/a", f"{base}/forbidden/b"],
        "shell": [f"{base}/app/{i}" for i in range(SHELL_PAGES)],
        "open": [f"{base}/open"],
    }


def _config(root: Path, urls: list[str]) -> PheasantConfig:
    for name in ("ws", "state", "exports"):
        (root / name).mkdir(parents=True, exist_ok=True)
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "rescue",
                "defaults": "standalone",
                "workspace_root": str(root / "ws"),
                "state_path": str(root / "state"),
                "exports_path": str(root / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "ingestion": {"extractor": {"html_text": True}},
            "sources": [
                {
                    "name": "intranet",
                    "type": "web_collection",
                    "urls": urls,
                    "connector": {"allow_experimental": True},
                    "sync": {"on_startup": False},
                }
            ],
        }
    )
    config.artifacts.index_on_save = False
    return config


def _as(person: str):
    return bind_identity(Identity(principal=person, method="entra_token", roles=("Contributor",)))


@pytest.fixture
def tools(tmp_path: Path, site: str):
    from pheasant.mcp_server.tools import PheasantTools

    urls = _urls(site)
    tools = PheasantTools(_config(tmp_path, [u for group in urls.values() for u in group]))
    tools.urls = urls
    yield tools
    tools.engine.close()


def _sync_and_open(tools) -> list[str]:
    from pheasant.sync import change_feed

    kb = tools.services.config.knowledge_base_id
    change_feed.pending(tools.engine.state, kb, rescue.CONSUMER)
    time.sleep(1.1)
    tools.engine.sync_source("intranet", "incremental")
    return rescue.tick(tools.engine.state, kb)


def test_sync_records_reasons_and_opens_a_job_for_every_sign_in_failure(tools) -> None:
    opened = _sync_and_open(tools)
    event = tools.engine.state.list_sync_events("intranet", limit=1)[0]
    reasons = {url: reason for _, url, reason in event["details"]["rescue_reasons"]}
    assert {reasons[u] for u in tools.urls["signin"] if "/login/" in u} == {"sign_in_page"}
    assert reasons[tools.urls["signin"][-2]] == "http_401"
    assert reasons[tools.urls["signin"][-1]] == "http_403"
    assert {reasons[u] for u in tools.urls["shell"]} == {"script_shell"}
    assert tools.urls["open"][0] not in reasons
    assert len(opened) == 1
    token = _as("dana@example.com")
    try:
        jobs = rescue.list_jobs(tools.services)["jobs"]
        assert len(jobs) == 1 and jobs[0]["source"] == "intranet"
        job = rescue.describe_job(tools.services, jobs[0]["job_id"])
    finally:
        reset_identity(token)
    listed = {u["url"] for u in job["urls"]}
    signed_in = [u for u, r in reasons.items() if r in rescue.SIGN_IN_REASONS]
    assert set(signed_in) <= listed
    assert len(signed_in) == SIGN_IN_PAGES
    assert job["pages"] == SIGN_IN_PAGES + SHELL_PAGES
    assert _sync_and_open(tools) == []
    audit = tools.engine.state.rows(
        "SELECT action FROM audit_events WHERE entity_id=?", (job["job_id"],)
    )
    assert [r["action"] for r in audit] == ["browser_job.opened"]


def test_rescued_pages_enter_the_sync_and_the_token_is_bound_and_single_use(tools) -> None:
    _sync_and_open(tools)
    token = _as("dana@example.com")
    try:
        job_id = rescue.list_jobs(tools.services)["jobs"][0]["job_id"]
        ticket = rescue.issue_token(tools.services, job_id)
        urls = ticket["urls"]
        foreign = [rescue.RescuedItem(url="https://elsewhere.example/x", text="x")]
        with pytest.raises(ServiceError) as refused:
            rescue.submit_items(tools.services, job_id, ticket["token"], foreign)
        assert refused.value.code == "RESCUE_URL_REFUSED"
        items = [
            rescue.RescuedItem(url=u, html=f"<html><body><p>Inside page {i} quarterly</p>")
            for i, u in enumerate(urls)
        ]
        done = rescue.submit_items(tools.services, job_id, ticket["token"], items)
        assert done["status"] == "done" and done["pages_read"] == len(urls)
        assert "dana's browser" in done["health"]
        with pytest.raises(ServiceError) as reused:
            rescue.submit_items(tools.services, job_id, ticket["token"], items[:1])
        assert reused.value.code == "RESCUE_TOKEN_REFUSED"
    finally:
        reset_identity(token)
    other = _as("eve@example.com")
    try:
        with pytest.raises(ServiceError):
            rescue.issue_token(tools.services, job_id)
    finally:
        reset_identity(other)
    tools.engine.sync_source("intranet", "incremental")
    held = tools.engine.state.rows(
        "SELECT COUNT(*) AS n FROM artifacts WHERE source_id=?", ("intranet",)
    )
    assert int(held[0]["n"]) == len(urls) + 1
    latest = tools.engine.state.list_sync_events("intranet", limit=1)[0]["details"]
    assert "rescue_reasons" not in latest and not latest.get("unreadable_items")
    found = tools.engine.state.rows(
        "SELECT COUNT(*) AS n FROM chunks WHERE source_id=? AND text LIKE ?",
        ("intranet", "%quarterly%"),
    )
    assert int(found[0]["n"]) >= len(urls)
    from pheasant.sync.health import source_health

    health = source_health(tools.engine.state, dict(tools.engine.state.get_source("intranet")))
    assert health["rescue"]["pages"] == len(urls)
    assert health["rescue"]["text"].startswith(f"{len(urls)} of {len(urls)} pages read by dana")


def test_an_expired_token_and_another_persons_token_are_refused(tools) -> None:
    _sync_and_open(tools)
    token = _as("dana@example.com")
    try:
        job_id = rescue.list_jobs(tools.services)["jobs"][0]["job_id"]
        ticket = rescue.issue_token(tools.services, job_id)
        late = rescue.issue_token(tools.services, job_id)
        tools.engine.state.execute(
            "UPDATE browser_job_tokens SET expires_at=? WHERE job_id=? AND issued_at=?",
            (time.time() - 1, job_id, late["expires_at"] - rescue.TOKEN_SECONDS),
        )
        item = [rescue.RescuedItem(url=ticket["urls"][0], text="x")]
        with pytest.raises(ServiceError) as expired:
            rescue.submit_items(tools.services, job_id, late["token"], item)
        assert "expired" in str(expired.value)
    finally:
        reset_identity(token)
    eve = _as("eve@example.com")
    try:
        with pytest.raises(ServiceError) as foreign:
            rescue.submit_items(tools.services, job_id, ticket["token"], item)
        assert foreign.value.code == "RESCUE_TOKEN_REFUSED"
    finally:
        reset_identity(eve)


def test_a_zip_goes_through_the_archive_reader(tools) -> None:
    _sync_and_open(tools)
    token = _as("dana@example.com")
    try:
        job_id = rescue.list_jobs(tools.services)["jobs"][0]["job_id"]
        ticket = rescue.issue_token(tools.services, job_id)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            pages = []
            for i, url in enumerate(ticket["urls"][:3]):
                archive.writestr(f"pages/{i}.md", f"# Page {i}\n\nExported text {i}.\n")
                pages.append({"file": f"pages/{i}.md", "url": url})
            archive.writestr("manifest.json", json.dumps({"pages": pages}))
        done = rescue.submit_archive(tools.services, job_id, ticket["token"], buffer.getvalue())
    finally:
        reset_identity(token)
    assert len(done["stored"]) == 3 and done["status"] == "open"


def test_no_mcp_tool_can_fulfil_a_job() -> None:
    from pheasant_capture.permissions import AGENT_TOOLS, MCP

    assert {"list_browser_jobs", "describe_browser_job"} <= set(AGENT_TOOLS)
    assert not [name for name in MCP if "browser" in name and name not in AGENT_TOOLS]


def test_rescue_routes_are_guarded_for_people() -> None:
    from pheasant.security.extension_clients import CAPTURE_PREFIXES

    assert "/browser-jobs" in CAPTURE_PREFIXES and "/me/browser-jobs" in CAPTURE_PREFIXES


def _job_for(state: Any, kb: str, source: str, urls: list[str]) -> str:
    from pheasant.sync.change_feed import Change

    change = Change(
        id="evt-1",
        source_id=source,
        status="degraded",
        finished_at="2026-12-21T00:00:00Z",
        details={
            "rescue_reasons": [[f"p/{i}.html", u, "sign_in_page"] for i, u in enumerate(urls)]
        },
    )
    return rescue.open_jobs(state, kb, [change])[0]


def test_a_shared_kb_keeps_rescued_pages_private_until_checked(region: dict[str, Any]) -> None:
    from pheasant.persistence import private_scope, workspace_scope

    client, dana, eve = region["client"], region["dana"], region["eve"]
    state = region["state"]
    kb = region["tools"].services.config.knowledge_base_id
    urls = ["https://intranet.example/a", "https://intranet.example/b"]
    with workspace_scope.system():
        job_id = _job_for(state, kb, "docs", urls)
    listed = client.get("/me/browser-jobs", headers=dana)
    assert listed.status_code == 200, listed.text
    job = next(j for j in listed.json()["jobs"] if j["job_id"] == job_id)
    assert job["pages"] == 2 and job["private_until_checked"] is True
    assert job["readers"] == "everyone"
    assert client.get("/me/browser-jobs", headers=region["token"]).status_code == 401
    ticket = client.post(f"/browser-jobs/{job_id}/token", headers=dana).json()
    stolen = client.post(
        f"/browser-jobs/{job_id}/items",
        json={"token": ticket["token"], "items": [{"url": urls[0], "text": "x"}]},
        headers=eve,
    )
    assert stolen.status_code == 403 and stolen.json()["code"] == "RESCUE_TOKEN_REFUSED"
    sent = client.post(
        f"/browser-jobs/{job_id}/items",
        json={"token": ticket["token"], "items": [{"url": u, "text": "inside"} for u in urls]},
        headers=dana,
    )
    assert sent.status_code == 200, sent.text
    assert all(item["private"] for item in sent.json()["stored"])
    marks = {
        (m["path_prefix"], str(m["owner_principal"]).lower())
        for m in private_scope.marks(state, kb)
    }
    assert ("p/0.html", "dana@example.com") in marks
    refused = client.post(f"/browser-jobs/{job_id}/check", json={"url": urls[0]}, headers=eve)
    assert refused.status_code == 403
    checked = client.post(f"/browser-jobs/{job_id}/check", json={"url": urls[0]}, headers=dana)
    assert checked.status_code == 200, checked.text
    left = {m["path_prefix"] for m in private_scope.marks(state, kb)}
    assert "p/0.html" not in left and "p/1.html" in left
    with workspace_scope.system():
        actions = [
            r["action"]
            for r in state.rows(
                "SELECT action FROM audit_events WHERE entity_id=? ORDER BY 1", (job_id,)
            )
        ]
    assert {"browser_job.opened", "browser_job.started", "browser_job.rescued"} <= set(actions)
    assert "browser_job.checked" in actions


SITES = 29


def _refused_event(source: str, urls: list[str], number: int = 1) -> Any:
    from pheasant.sync.change_feed import Change

    return Change(
        id=f"evt-{number}",
        source_id=source,
        status="degraded",
        finished_at="2026-12-21T00:00:00Z",
        details={
            "rescue_reasons": [[f"p/{i}.html", url, "http_403"] for i, url in enumerate(urls)]
        },
    )


def _many() -> list[str]:
    return [f"https://site{i}.example/page" for i in range(SITES)]


def _activity(tools) -> dict[str, Any]:
    from pheasant.jobs import JobRegistry
    from pheasant.services import activity

    return activity.list_activity(tools.services, JobRegistry())


def _listed(tools, urls: list[str]) -> None:
    from pheasant.services import source_urls

    source_urls.edit_urls(
        tools.services, source_urls.UrlEditRequest(source_name="intranet", add=urls, sync=False)
    )


def test_refused_sites_are_one_item_needing_attention_and_never_active_work(tools) -> None:
    state, kb = tools.engine.state, tools.services.config.knowledge_base_id
    assert len(rescue.open_jobs(state, kb, [_refused_event("intranet", _many())])) == SITES
    listing = _activity(tools)
    items = [i for i in listing["items"] if i["kind"] == "capture:browser_job"]
    assert listing["active_count"] == 0
    assert len(items) == 1
    item = items[0]
    assert item["id"] == "capture:pages:intranet"
    assert item["state"] == "attention" and item["active"] is False and item["clearable"] is True
    assert item["label"] == "29 pages of intranet on 29 sites could not be read"
    assert "Not running" in item["progress"]["detail"] and "HTTP 403" in item["progress"]["detail"]
    assert item["attention"]["pages"] == SITES and len(item["attention"]["sites"]) == SITES
    assert listing["counts"]["attention"] == 1 and listing["counts"]["waiting"] == 0


def test_dismissing_a_site_or_the_group_holds_until_the_pages_change(tools) -> None:
    from pheasant.services import activity
    from pheasant.sync.health import source_health

    state, kb = tools.engine.state, tools.services.config.knowledge_base_id
    urls = _many()
    rescue.open_jobs(state, kb, [_refused_event("intranet", urls)])
    assert activity.clear_extension_activity(tools.services) == {"cleared": 0}
    one = activity.clear_extension_activity(
        tools.services, None, "capture:pages:intranet|https://site3.example"
    )
    assert one == {"cleared": 1}
    held = browser_pages.groups(tools.services)[0]
    assert held["site_count"] == SITES - 1
    assert "https://site3.example" not in {s["site"] for s in held["sites"]}
    assert activity.clear_extension_activity(tools.services, None, "capture:pages:intranet") == {
        "cleared": SITES - 1
    }
    assert browser_pages.groups(tools.services) == []
    assert rescue.open_jobs(state, kb, [_refused_event("intranet", urls, 2)]) == []
    assert browser_pages.groups(tools.services) == []
    fresh = "https://site3.example/new"
    assert len(rescue.open_jobs(state, kb, [_refused_event("intranet", [*urls, fresh], 3)])) == 1
    again = browser_pages.groups(tools.services)[0]
    assert (again["pages"], again["sites"][0]["site"]) == (1, "https://site3.example")
    assert browser_pages.dismiss(tools.services, "intranet")["dismissed"] == 1
    assert browser_pages.reopen(tools.services, "intranet")["reopened"] == SITES
    back = browser_pages.groups(tools.services)[0]
    assert (back["site_count"], back["pages"]) == (SITES, SITES + 1)
    browser_pages.dismiss(tools.services, "intranet")
    _sync_and_open(tools)
    health = source_health(state, dict(state.get_source("intranet")))
    assert health["rescue"]["unread"]["pages"] >= SITES + 1
    assert "not readable by the region" in health["rescue"]["text"]


def test_a_reader_cannot_set_a_shared_sources_pages_aside(tools) -> None:
    from pheasant.security.authorization import PermissionDenied

    state, kb = tools.engine.state, tools.services.config.knowledge_base_id
    rescue.open_jobs(state, kb, [_refused_event("intranet", _many()[:2])])
    token = bind_identity(
        Identity(principal="rae@example.com", method="entra_token", roles=("Reader",))
    )
    try:
        assert browser_pages.groups(tools.services)[0]["can_dismiss"] is False
        with pytest.raises((PermissionDenied, ServiceError)):
            browser_pages.dismiss(tools.services, "intranet")
    finally:
        reset_identity(token)
    assert browser_pages.groups(tools.services)[0]["site_count"] == 2


def test_the_sweep_recovers_rows_already_stored_and_can_run_twice(tools) -> None:
    from datetime import UTC, datetime, timedelta

    state, kb = tools.engine.state, tools.services.config.knowledge_base_id
    urls = _many()[:4]
    _listed(tools, urls[:3])
    rescue.open_jobs(state, kb, [_refused_event("intranet", urls)])
    rescue.open_jobs(state, kb, [_refused_event("gone-source", ["https://gone.example/a"], 2)])
    first = browser_pages.sweep(state)
    assert first == {"resolved": 2, "trimmed": 0, "expired": 0}
    assert browser_pages.groups(tools.services)[0]["site_count"] == 3
    assert browser_pages.sweep(state) == {"resolved": 0, "trimmed": 0, "expired": 0}
    kept = browser_pages.groups(tools.services)[0]["sites"][0]["job_id"]
    rescue.set_every_sync(tools.services, kept, True)
    later = datetime.now(UTC) + timedelta(days=browser_pages.EXPIRE_DAYS, minutes=1)
    assert browser_pages.sweep(state, later)["expired"] == 2
    assert [s["job_id"] for s in browser_pages.groups(tools.services)[0]["sites"]] == [kept]
    assert rescue.open_jobs(state, kb, [_refused_event("intranet", urls[:3], 3)]) == []


def test_a_page_read_since_leaves_the_list(tools) -> None:
    state, kb = tools.engine.state, tools.services.config.knowledge_base_id
    _sync_and_open(tools)
    held = state.rows("SELECT relative_path FROM artifacts WHERE source_id='intranet'")
    path = next(str(r["relative_path"]) for r in held if "open" in str(r["relative_path"]))
    from pheasant.sync.change_feed import Change

    rescue.open_jobs(
        state,
        kb,
        [
            Change(
                id="evt-9",
                source_id="intranet",
                status="healthy",
                finished_at="2026-12-21T00:00:00Z",
                details={"rescue_reasons": [[path, tools.urls["open"][0], "http_403"]]},
            )
        ],
    )
    before = browser_pages.groups(tools.services)[0]["pages"]
    state.execute(
        "UPDATE artifacts SET last_indexed_at='2099-01-01T00:00:00Z' WHERE relative_path=?", (path,)
    )
    assert browser_pages.sweep(state)["trimmed"] == 1
    assert browser_pages.groups(tools.services)[0]["pages"] == before - 1


def test_dropping_the_pages_takes_them_off_the_source(tools) -> None:
    state, kb = tools.engine.state, tools.services.config.knowledge_base_id
    urls = _many()[:2]
    _listed(tools, urls)
    rescue.open_jobs(state, kb, [_refused_event("intranet", urls)])
    done = browser_pages.dismiss(
        tools.services, "intranet", "https://site0.example", drop_pages=True
    )
    assert done["dropped"]["removed"] == [urls[0]]
    listed = json.loads(state.get_source("intranet")["config_json"])["urls"]
    assert urls[0] not in listed and urls[1] in listed
