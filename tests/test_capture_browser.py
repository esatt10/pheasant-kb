from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("pheasant_capture")

from fastapi.testclient import TestClient  # noqa: E402

from pheasant.api.app import create_app  # noqa: E402
from pheasant.config.identity import PINNED_CHROMIUM_EXTENSION_ID  # noqa: E402
from pheasant.persistence import workspace_scope  # noqa: E402
from pheasant.security import entra  # noqa: E402
from tests.fake_realtime import free_port, serve, stop  # noqa: E402
from tests.test_entra_identity import BASE, SHARED, Tenant, _config  # noqa: E402
from tests.test_extension_oauth import _sign_in  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BROWSER = ROOT / "extensions" / "capture" / "browser"
EXTENSION = BROWSER / "dist" / "chromium-test"
POPUP = f"chrome-extension://{PINNED_CHROMIUM_EXTENSION_ID}/popup.html"
SELECTED = "forages for leaves at dusk"
ARTICLE = (
    "<!doctype html><html><head><title>Quokka habits</title></head><body>"
    "<nav>Menu</nav><article><h1>Quokka habits</h1>"
    "<p>The quokka forages for leaves at dusk on Rottnest.</p>"
    "<form><input type='password' value='hunter2'><textarea>my secret draft</textarea></form>"
    "<div contenteditable='true'>typed private words</div>"
    "</article></body></html>"
)
SELECT_TEXT = """(text) => {
  const walker = document.createTreeWalker(document.querySelector("article"), NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const at = node.data.indexOf(text);
    if (at >= 0) {
      const range = document.createRange();
      range.setStart(node, at);
      range.setEnd(node, at + text.length);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      return true;
    }
  }
  return false;
}"""


def _unavailable(reason: str) -> None:
    if os.environ.get("PHEASANT_REQUIRE_BROWSER") == "1":
        pytest.fail(reason)
    pytest.skip(reason)


def _playwright() -> Any:
    try:
        from playwright import sync_api
    except ImportError:
        _unavailable("Playwright is not installed")
    return sync_api


def _built_extension() -> Path:
    node = shutil.which("node")
    if node is None:
        _unavailable("Node.js is needed to build the browser extension")
    subprocess.run(
        [node, str(BROWSER / "build.mjs"), "--test-host", "127.0.0.1"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        timeout=300,
    )
    return EXTENSION


class _Pages(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = ARTICLE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        return


@contextmanager
def _page_server() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Pages)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/article.html"
    finally:
        server.shutdown()
        server.server_close()


class Region:
    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, row_security: bool = False
    ) -> None:
        tenant = Tenant()
        issued = tenant.claims
        tenant.claims = lambda **overrides: issued(**{"roles": ["Contributor"], **overrides})
        monkeypatch.setattr(entra, "_http_json", tenant.http)
        monkeypatch.setenv("PHEASANT_API_TOKEN", SHARED)
        monkeypatch.setenv("PHEASANT_ENTRA_CLIENT_SECRET", "client-secret")
        config = _config(tmp_path)
        config.artifacts.index_on_save = False
        config.storage.row_security = row_security
        self.row_security = row_security
        self.app = create_app(config, config_path=str(tmp_path / "pheasant.yaml"))
        self.server, self.thread, self.url = serve(self.app, free_port())
        self.tokens = _sign_in(TestClient(self.app, base_url=BASE, follow_redirects=False), tenant)

    def call(
        self, method: str, path: str, body: Any = None, knowledge_base: str | None = None
    ) -> tuple[int, Any]:
        headers = {
            "Authorization": f"Bearer {self.tokens['access_token']}",
            "Content-Type": "application/json",
            "X-Pheasant-Extension": PINNED_CHROMIUM_EXTENSION_ID,
            "X-Pheasant-Extension-Protocol": "1",
        }
        if knowledge_base:
            headers["X-Pheasant-Knowledge-Base"] = knowledge_base
        request = urllib.request.Request(
            f"{self.url}/{path}",
            method=method,
            data=None if body is None else json.dumps(body).encode("utf-8"),
            headers=headers,
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode("utf-8")

    def close(self) -> None:
        stop(self.server, self.thread)
        self.app.state.engine.close()
        if self.row_security:
            workspace_scope.configure("")


def _launch(sync_api: Any, playwright: Any, profile: Path, extension: Path) -> Any:
    try:
        return playwright.chromium.launch_persistent_context(
            str(profile),
            channel="chromium",
            headless=True,
            args=[f"--disable-extensions-except={extension}", f"--load-extension={extension}"],
        )
    except sync_api.Error as exc:
        _unavailable(f"Chromium with extensions is unavailable: {exc}")
    raise AssertionError("unreachable")


def _worker(context: Any) -> Any:
    deadline = time.monotonic() + 30
    while not context.service_workers and time.monotonic() < deadline:
        time.sleep(0.2)
    assert context.service_workers, "the extension's service worker did not start"
    return context.service_workers[0]


def _seed(worker: Any, region: Region) -> None:
    session = {
        "accessToken": region.tokens["access_token"],
        "refreshToken": region.tokens["refresh_token"],
        "expiresAt": int(time.time() * 1000) + 3_600_000,
    }
    settings = {
        "regionUrl": region.url,
        "knowledgeBase": "",
        "knowledgeBaseName": "",
        "private": None,
    }
    worker.evaluate(
        "async ([settings, session]) => chrome.storage.local.set({ settings, session })",
        [settings, session],
    )


def _first_run(page: Any, name: str) -> str:
    reply = _message(
        page,
        {"type": "chooseKnowledgeBase", "create": True, "name": name, "visibility": "everyone"},
    )
    assert reply["ok"], reply
    return reply["knowledgeBase"]


def _message(page: Any, payload: dict[str, Any]) -> dict[str, Any]:
    return page.evaluate("(message) => chrome.runtime.sendMessage(message)", payload)


def _tab_id(page: Any, url: str) -> int:
    return page.evaluate(
        "(url) => chrome.tabs.query({}).then((tabs) => tabs.find((tab) => tab.url === url)?.id)",
        url,
    )


def _await_visible(region: Region, token: str, knowledge_base: str) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        status, answer = region.call(
            "GET",
            f"visibility/wait?token={urllib.parse.quote(token)}&timeout_seconds=10",
            knowledge_base=knowledge_base,
        )
        assert status == 200, answer
        if answer["visible"]:
            return
    raise AssertionError("the capture never became searchable")


def test_a_page_is_saved_starred_and_its_highlight_shown_again_on_revisit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync_api = _playwright()
    extension = _built_extension()
    region = Region(tmp_path, monkeypatch)
    try:
        with _page_server() as page_url, sync_api.sync_playwright() as playwright:
            context = _launch(sync_api, playwright, tmp_path / "profile", extension)
            try:
                popup = context.new_page()
                popup.goto(POPUP)
                worker = _worker(context)
                assert worker.url.split("/")[2] == PINNED_CHROMIUM_EXTENSION_ID
                popup.get_by_role("button", name="Sign in with Microsoft").wait_for(timeout=30000)
                popup.get_by_text("Set up Pheasant capture").wait_for(timeout=30000)
                _seed(worker, region)
                knowledge_base = _first_run(popup, "field-notes")

                article = context.new_page()
                article.goto(page_url)
                assert article.evaluate(SELECT_TEXT, SELECTED)
                tab = _tab_id(popup, page_url)

                saved = _message(popup, {"type": "save", "tabId": tab, "note": "check later"})
                assert saved["ok"], saved
                capture_id = saved["capture"]["capture_id"]
                assert saved["capture"]["highlights"] == 1

                starred = _message(popup, {"type": "star", "tabId": tab})
                assert starred["ok"] and starred["capture"]["capture_id"] == capture_id
                status, detail = region.call("GET", f"captures/{capture_id}")
                assert status == 200
                assert detail["note"] == "check later"
                assert [mark["exact"] for mark in detail["highlight_items"]] == [SELECTED]

                article.reload()
                revisit = _message(popup, {"type": "status", "tabId": tab})
                assert revisit["starred"] is True
                assert revisit["captureId"] == capture_id
                assert [mark["exact"] for mark in revisit["highlights"]] == [SELECTED]

                _await_visible(region, saved["capture"]["visibility"]["token"], knowledge_base)
                query = urllib.parse.urlencode(
                    {"path": saved["capture"]["path"], "source": saved["capture"]["source"]}
                )
                status, stored = region.call(
                    "GET", f"documents/content?{query}", knowledge_base=knowledge_base
                )
                assert status == 200, stored
                text = json.dumps(stored)
                assert "quokka" in text
                for secret in ("hunter2", "my secret draft", "typed private words"):
                    assert secret not in text
            finally:
                context.close()
    finally:
        region.close()


def test_a_capture_made_offline_waits_in_the_spool_and_is_sent_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync_api = _playwright()
    extension = _built_extension()
    region = Region(tmp_path, monkeypatch)
    try:
        with _page_server() as page_url, sync_api.sync_playwright() as playwright:
            context = _launch(sync_api, playwright, tmp_path / "profile", extension)
            try:
                popup = context.new_page()
                popup.goto(POPUP)
                worker = _worker(context)
                _seed(worker, region)
                _first_run(popup, "field-notes")
                article = context.new_page()
                article.goto(page_url)
                tab = _tab_id(popup, page_url)

                unreachable = f"http://127.0.0.1:{free_port()}"
                _message(popup, {"type": "settings", "patch": {"regionUrl": unreachable}})
                queued = _message(popup, {"type": "star", "tabId": tab})
                assert queued["ok"] and queued["queued"] is True
                spooled = worker.evaluate("() => chrome.storage.local.get('spool')")["spool"]
                assert len(spooled) == 1

                _message(popup, {"type": "settings", "patch": {"regionUrl": region.url}})
                assert _message(popup, {"type": "flush"})["sent"] == 1
                assert _message(popup, {"type": "flush"})["sent"] == 0
                assert worker.evaluate("() => chrome.storage.local.get('spool')")["spool"] == []

                status, listed = region.call(
                    "GET", f"captures?url={urllib.parse.quote(page_url, safe='')}"
                )
                assert status == 200
                assert listed["count"] == 1
            finally:
                context.close()
    finally:
        region.close()


S12_PAGE = "Quokka habits"
S12_SELECTED = "forages for leaves at dusk"
CAPTURE_UI_TEXT = b"Nothing added yet."


def _require_capture_ui() -> None:
    dist = Path(os.environ.get("PHEASANT_UI_DIST") or ROOT / "ui" / "dist")
    scripts = sorted((dist / "assets").glob("*.js")) if dist.is_dir() else []
    rebuild = "cd ui && PHEASANT_BUILD_EXTENSIONS=gtm,workplace,capture npm run build"
    if not scripts:
        pytest.fail(f"the web UI is not built at {dist}; run: {rebuild}")
    if not any(CAPTURE_UI_TEXT in script.read_bytes() for script in scripts):
        pytest.fail(f"the web UI at {dist} was built without the capture extension; run: {rebuild}")


def test_the_capture_extension_declares_the_three_workspace_pages() -> None:
    from pheasant.extensions import extension_ui_routes

    routes = extension_ui_routes()
    assert {"/captures", "/trail", "/agent-research"} <= routes


def _tab(page: Any) -> str:
    return page.locator('[role="tab"][aria-selected="true"]').first.inner_text().strip()


def _signed_in(context: Any, region: Region) -> None:
    token = region.tokens["access_token"]
    context.add_init_script(f"sessionStorage.setItem('pheasant.api.token', {token!r})")


def test_the_workspace_pages_list_captures_and_open_them_with_highlights(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync_api = _playwright()
    _require_capture_ui()
    region = Region(tmp_path, monkeypatch)
    try:
        status, saved = region.call(
            "POST",
            "captures",
            {
                "url": "https://example.test/quokka",
                "title": S12_PAGE,
                "text": f"The quokka {S12_SELECTED} on Rottnest.",
                "highlights": [{"exact": S12_SELECTED}],
                "origin": "capture",
            },
        )
        assert status < 300, saved
        capture_id = saved["capture_id"]
        with sync_api.sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                context = browser.new_context()
                _signed_in(context, region)
                page = context.new_page()
                page.goto(f"{region.url}/captures")
                page.get_by_role("heading", name="Captures and research").wait_for(timeout=30000)
                assert _tab(page) == "Captures"
                page.get_by_text(S12_PAGE).wait_for(timeout=30000)
                page.get_by_role("radio", name="Added").click()
                page.get_by_text("Nothing added yet").wait_for(timeout=30000)
                page.get_by_role("radio", name="All").click()
                page.get_by_role("button", name="Open").first.click()
                page.wait_for_function("CSS.highlights.has('pheasant-capture')", timeout=60000)
                page.goto(f"{region.url}/trail")
                page.get_by_text("Passive collection").wait_for(timeout=30000)
                assert _tab(page) == "Trail"
                page.goto(f"{region.url}/agent-research")
                page.get_by_role("heading", name="No agent searches yet").wait_for(timeout=30000)
                assert _tab(page) == "Agent research"
                page.get_by_role("tab", name="Trail").click()
                page.wait_for_url("**/trail")
                page.goto(f"{region.url}/trail?capture={capture_id}")
                page.locator(".capture-row--focus").wait_for(timeout=30000)
                assert _tab(page) == "Captures"
                page.goto(f"{region.url}/?capture={capture_id}")
                page.get_by_title(re.compile(r"^Questions are answered only from")).first.wait_for(
                    timeout=30000
                )
                assert "capture=" not in page.url
            finally:
                browser.close()
    finally:
        region.close()


def test_a_capture_is_marked_private_and_shared_again_in_one_click(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync_api = _playwright()
    _require_capture_ui()
    region = Region(tmp_path, monkeypatch, row_security=True)
    try:
        status, saved = region.call(
            "POST",
            "captures",
            {
                "url": "https://example.test/mark",
                "title": "Mark me",
                "text": "Mark me now.",
                "origin": "capture",
            },
        )
        assert status < 300, saved
        capture_id = saved["capture_id"]
        with sync_api.sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                context = browser.new_context()
                _signed_in(context, region)
                page = context.new_page()
                page.goto(f"{region.url}/captures")
                page.get_by_text("Mark me").wait_for(timeout=30000)
                row = page.get_by_role("listitem").filter(has_text="Mark me")
                row.get_by_role("button", name="Make private").click()
                page.get_by_text("Private", exact=True).wait_for(timeout=30000)
                status, detail = region.call("GET", f"captures/{capture_id}")
                assert status == 200 and detail["private"] is True
                row.get_by_role("button", name="Make shared").click()
                page.get_by_text("Shared", exact=True).wait_for(timeout=30000)
                status, detail = region.call("GET", f"captures/{capture_id}")
                assert status == 200 and detail["private"] is False
            finally:
                browser.close()
    finally:
        region.close()


SIGNED_IN = (
    "<!doctype html><html><body><article><p>Members-only roadmap: {n}.</p></article></body></html>"
)
SIGN_IN_FORM = "<html><body><form><input type='password' name='pw'></form></body></html>"


class _SignInSite(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        signed_in = "session=ok" in (self.headers.get("Cookie") or "")
        number = self.path.rsplit("/", 1)[-1]
        body = (SIGNED_IN.format(n=number) if signed_in else SIGN_IN_FORM).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        return


def _refuse(region: Region, urls: list[str]) -> None:
    from pheasant_capture import rescue

    from pheasant.sync.change_feed import Change

    state, config = region.app.state.state, region.app.state.config
    reasons = [[f"p/{n}.html", url, "http_403"] for n, url in enumerate(urls)]
    rescue.open_jobs(
        state,
        config.knowledge_base_id,
        [
            Change(
                "evt-many", "docs", "degraded", "2026-12-21T00:00:00Z", {"rescue_reasons": reasons}
            )
        ],
    )


def test_refused_sites_are_one_attention_item_with_dismiss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync_api = _playwright()
    _require_capture_ui()
    region = Region(tmp_path, monkeypatch)
    try:
        _refuse(region, [f"https://site{n}.example/a" for n in range(29)])
        with sync_api.sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                context = browser.new_context()
                _signed_in(context, region)
                page = context.new_page()
                page.goto(f"{region.url}/activity")
                group = page.get_by_role("region", name="Needs attention")
                group.get_by_text("29 pages of docs on 29 sites could not be read").wait_for(
                    timeout=30000
                )
                assert group.locator("li.activity-row").count() == 1
                page.get_by_text("Nothing running.").wait_for(timeout=30000)
                assert page.get_by_role("region", name="In progress").count() == 0
                group.get_by_text("Show all 29 sites").click()
                group.get_by_role("button", name="Dismiss site3.example").click()
                group.get_by_text("28 pages of docs on 28 sites could not be read").wait_for(
                    timeout=30000
                )
                group.get_by_role("button", name=re.compile("^Dismiss 28 pages")).click()
                group.wait_for(state="detached", timeout=30000)
                page.goto(f"{region.url}/captures")
                notes = page.get_by_role("region", name="Pages your sources could not read")
                notes.get_by_role("button", name="Ask again").click()
                notes.get_by_role("link", name="Decide in Activity").wait_for(timeout=30000)
            finally:
                browser.close()
    finally:
        region.close()


def test_a_sign_in_job_is_read_with_the_browser_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant_capture import rescue

    from pheasant.sync.change_feed import Change

    sync_api = _playwright()
    extension = _built_extension()
    region = Region(tmp_path, monkeypatch)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SignInSite)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{server.server_address[1]}"
    urls = [f"{site}/wiki/{n}" for n in range(6)]
    state = region.app.state.state
    kb = region.app.state.config.knowledge_base_id
    reasons = [[f"wiki/{n}.html", url, "sign_in_page"] for n, url in enumerate(urls)]
    change = Change(
        "evt-browser", "docs", "degraded", "2026-12-21T00:00:00Z", {"rescue_reasons": reasons}
    )
    job_id = rescue.open_jobs(state, kb, [change])[0]
    try:
        with sync_api.sync_playwright() as playwright:
            context = _launch(sync_api, playwright, tmp_path / "profile", extension)
            try:
                context.add_cookies([{"name": "session", "value": "ok", "url": site}])
                popup = context.new_page()
                popup.goto(POPUP)
                worker = _worker(context)
                _seed(worker, region)
                worker.evaluate(
                    "() => { globalThis.__asked = [];"
                    " const note = (k) => async (p) => { __asked.push([k, p]); return true; };"
                    " chrome.permissions.contains = async () => false;"
                    " chrome.permissions.request = note('request');"
                    " chrome.permissions.remove = note('remove'); }"
                )
                listed = _message(popup, {"type": "browserJobs"})
                assert listed["ok"], listed
                job = next(j for j in listed["jobs"] if j["job_id"] == job_id)
                assert job["pages"] == len(urls)
                popup.goto(f"{POPUP}?jobs=1")
                popup.get_by_role("heading", name="6 pages on 1 site").wait_for(timeout=30000)
                popup.get_by_role("button", name="Read with my browser").click()
                popup.get_by_text("Read 6 pages.").wait_for(timeout=60000)
                popup.get_by_role("heading", name="No pages are waiting").wait_for(timeout=30000)
                asked = worker.evaluate("() => globalThis.__asked")
                origin = {"origins": [f"{site}/*"]}
                assert asked == [["request", origin], ["remove", origin]]
            finally:
                context.close()
        held = state.rows(
            "SELECT url, content FROM rescued_pages WHERE job_id=? ORDER BY url", (job_id,)
        )
        assert [r["url"] for r in held] == sorted(urls)
        assert all("Members-only roadmap" in r["content"] for r in held)
        assert not any("password" in r["content"] for r in held)
    finally:
        server.shutdown()
        server.server_close()
        region.close()
