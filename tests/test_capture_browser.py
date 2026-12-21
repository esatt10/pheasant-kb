from __future__ import annotations

import json
import os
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
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        tenant = Tenant()
        issued = tenant.claims
        tenant.claims = lambda **overrides: issued(**{"roles": ["Contributor"], **overrides})
        monkeypatch.setattr(entra, "_http_json", tenant.http)
        monkeypatch.setenv("PHEASANT_API_TOKEN", SHARED)
        monkeypatch.setenv("PHEASANT_ENTRA_CLIENT_SECRET", "client-secret")
        config = _config(tmp_path)
        config.artifacts.index_on_save = False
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
