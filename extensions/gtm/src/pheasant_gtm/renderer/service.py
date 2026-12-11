"""``POST /render/robots``: load one HTTPS page in a browser and return its HTML.

One page at a time per process (a second request is answered 429, retryable),
each in a fresh browser context with service workers blocked, downloads off,
images, media and fonts never requested, and every connection through the
egress proxy. The page's own scripts run; that is the point, and it is why
this process holds nothing worth taking. What comes back is the DOM serialized
after load, which GTM's parser reads as untrusted HTML.

The service refuses to start without its token, and refuses an unsigned
request: on a shared container network every tier could otherwise use it as a
browser.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from pheasant_gtm.renderer.egress import EgressProxy, Refused, admit
from pheasant_gtm.robots import ROBOTS_LIMIT, USER_AGENT, allowed

TOKEN = "PHEASANT_GTM_RENDERER_TOKEN"
NAVIGATION_SECONDS = 15
SETTLE_SECONDS = 5
MAX_HTML = 3_000_000
_BODY_LIMIT = ROBOTS_LIMIT * 6 + 8192
_REDIRECTS = {301, 302, 303, 307, 308}
#: What a page may request. Everything that only paints is skipped.
BLOCKED_RESOURCES = frozenset({"image", "media", "font", "eventsource"})
# Loopback is bypassed by default; `<-loopback>` sends it through the proxy,
# which refuses it. WebRTC may not open UDP around the proxy.
CHROMIUM_ARGS = (
    "--proxy-bypass-list=<-loopback>",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--dns-prefetch-disable",
    "--disable-dev-shm-usage",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-sync",
    "--disable-extensions",
    "--no-first-run",
)


class RenderRefused(Exception):
    """This page cannot be rendered (not https, not public, not a 200, too large)."""

    def __init__(self, reason: str, *, publisher_status: int | None = None):
        super().__init__(reason)
        self.publisher_status = publisher_status


class Browser(Protocol):
    def render(self, target: str, robots: str) -> tuple[str, str]: ...


class PlaywrightBrowser:
    """Chromium through Playwright, owned by one thread for its whole life."""

    def __init__(self, proxy: EgressProxy) -> None:
        self.proxy = proxy
        self._browser = None

    def _launch(self):
        from playwright.sync_api import sync_playwright

        playwright = sync_playwright().start()
        return playwright.chromium.launch(
            headless=True,
            proxy={"server": self.proxy.address, "bypass": "<-loopback>"},
            args=list(CHROMIUM_ARGS),
        )

    def render(self, target: str, robots: str) -> tuple[str, str]:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        if self._browser is None:
            self._browser = self._launch()
        self.proxy.budget.reset()
        context = self._browser.new_context(
            user_agent=USER_AGENT,
            proxy={"server": self.proxy.address, "bypass": "<-loopback>"},
            service_workers="block",
            accept_downloads=False,
            java_script_enabled=True,
            viewport={"width": 1280, "height": 2000},
            locale="en-US",
        )
        try:
            rate_limited = False
            authority = urlsplit(target).netloc

            def guard(route) -> None:
                nonlocal rate_limited
                if rate_limited:
                    with suppress(PlaywrightError):
                        route.abort("blockedbyclient")
                    return
                try:
                    if _guard(route, authority, robots):
                        rate_limited = True
                except PlaywrightError:
                    with suppress(PlaywrightError):
                        route.abort("blockedbyclient")

            context.route_web_socket("**/*", lambda socket: socket.close())
            context.route("**/*", guard)
            page = context.new_page()
            try:
                response = page.goto(
                    target, wait_until="domcontentloaded", timeout=NAVIGATION_SECONDS * 1000
                )
            except PlaywrightTimeout as exc:
                if rate_limited:
                    raise RenderRefused(
                        "the publisher rate limited rendering", publisher_status=429
                    ) from exc
                raise RenderRefused("the page did not load in time") from exc
            except PlaywrightError as exc:
                if rate_limited:
                    raise RenderRefused(
                        "the publisher rate limited rendering", publisher_status=429
                    ) from exc
                raise RenderRefused(_first_line(str(exc))) from exc
            if response is None or response.status != 200:
                status = response.status if response is not None else "no response"
                raise RenderRefused(
                    f"the page answered {status}", publisher_status=429 if rate_limited else None
                )
            try:
                page.wait_for_load_state("networkidle", timeout=SETTLE_SECONDS * 1000)
            except PlaywrightTimeout:
                pass  # a page that never goes quiet is read as it stands
            if rate_limited:
                raise RenderRefused("the publisher rate limited rendering", publisher_status=429)
            html = page.content()
            if len(html) > MAX_HTML:
                raise RenderRefused("the rendered page exceeded the size limit")
            return page.url, html
        finally:
            context.close()


def _guard(route, authority: str, robots: str) -> bool:
    request = route.request
    parts = urlsplit(request.url)
    if parts.scheme in {"data", "blob", "about"}:
        route.continue_()
        return False
    if (
        parts.scheme != "https"
        or parts.netloc != authority
        or parts.username is not None
        or request.method not in {"GET", "HEAD"}
        or request.resource_type in BLOCKED_RESOURCES
        or not allowed(robots, request.url)
    ):
        route.abort("blockedbyclient")
        return False
    # Chromium normally follows redirects without routing their destinations
    # through the handler. Refuse redirects before handing responses to it.
    response = route.fetch(max_redirects=0, max_retries=0, timeout=10_000)
    try:
        if response.status in _REDIRECTS or response.status == 429:
            route.abort("blockedbyclient")
        else:
            route.fulfill(response=response)
        return response.status == 429
    finally:
        response.dispose()


def _first_line(text: str) -> str:
    return text.strip().splitlines()[0][:200] if text.strip() else "the browser failed"


def check_target(target: object) -> str:
    """Refuse before the browser starts: https, a public host, port 443."""
    if not isinstance(target, str) or len(target) > 2048:
        raise RenderRefused("url must be a string of at most 2048 characters")
    parts = urlsplit(target)
    if parts.scheme != "https" or not parts.hostname:
        raise RenderRefused("the renderer reads https pages only")
    if parts.username or parts.password:
        raise RenderRefused("credentials in a URL are refused")
    try:
        admit(f"{parts.hostname}:{parts.port or 443}")
    except Refused as exc:
        raise RenderRefused(str(exc)) from exc
    return target


class RenderService:
    """The HTTP surface around one browser; the browser runs on one thread."""

    def __init__(self, browser: Browser, token: str, *, check=check_target) -> None:
        if not token:
            raise ValueError(f"{TOKEN} is required")
        self.browser = browser
        self.token = token
        self.check = check
        self._busy = threading.Lock()
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gtm-browser")

    def authorized(self, header: str | None) -> bool:
        given = (header or "").removeprefix("Bearer ").strip()
        return hmac.compare_digest(given.encode(), self.token.encode())

    def render(self, target: object, robots: object) -> tuple[int, dict]:
        try:
            target = self.check(target)
        except RenderRefused as exc:
            return 422, {"error": str(exc)}
        if not isinstance(robots, str) or len(robots) > ROBOTS_LIMIT or not allowed(robots, target):
            return 422, {"error": "robots.txt does not admit the requested page"}
        if not self._busy.acquire(blocking=False):
            return 429, {"error": "the renderer is reading another page"}
        try:
            future = self._thread.submit(self.browser.render, target, robots)
            try:
                final, html = future.result(timeout=NAVIGATION_SECONDS + SETTLE_SECONDS + 10)
            except FutureTimeout:
                return 504, {"error": "the page did not finish rendering in time"}
            except RenderRefused as exc:
                return 422, {"error": str(exc), "publisher_status": exc.publisher_status}
            except Exception as exc:  # noqa: BLE001 - reported, never a traceback to the caller
                return 502, {"error": f"the browser failed: {type(exc).__name__}"}
            return 200, {"url": final, "html": html, "robots_enforced": True}
        finally:
            self._busy.release()


def handler_for(service: RenderService) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "pheasant-gtm-renderer"

        def do_GET(self) -> None:  # noqa: N802 - http.server's name
            if self.path == "/health":
                self._send(200, {"status": "ok"})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/render/robots":
                self._send(404, {"error": "not found"})
                return
            if not service.authorized(self.headers.get("Authorization")):
                self._send(401, {"error": "a bearer token is required"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 < length <= _BODY_LIMIT:
                self._send(400, {"error": "a JSON body with a URL and robots rules is required"})
                return
            try:
                payload = json.loads(self.rfile.read(length))
                target, robots = payload.get("url"), payload.get("robots")
            except (ValueError, AttributeError):
                self._send(400, {"error": "a JSON body with a URL and robots rules is required"})
                return
            self._send(*service.render(target, robots))

        def _send(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            # One line per request, never the page or the token.
            sys.stderr.write(f"gtm-renderer {self.command} {self.path} {args[1:2]}\n")

    return Handler


def read_token() -> str:
    path = os.environ.get(f"{TOKEN}_FILE")
    if path:
        return Path(path).read_text(encoding="utf-8").strip()
    return os.environ.get(TOKEN, "").strip()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m pheasant_gtm.renderer")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8780)
    args = parser.parse_args(argv)
    token = read_token()
    if not token:
        raise SystemExit(f"{TOKEN} (or {TOKEN}_FILE) is required; the renderer will not start open")
    proxy = EgressProxy().start()
    service = RenderService(PlaywrightBrowser(proxy), token)
    server = ThreadingHTTPServer((args.host, args.port), handler_for(service))
    server.daemon_threads = True
    print(f"gtm-renderer listening on {args.host}:{args.port}", file=sys.stderr, flush=True)
    server.serve_forever()
