"""Ask the optional renderer to run a page's own scripts, then read the result.

The parser never executes publisher JavaScript, so a page whose content is
built by script reads as a ``script_shell``: markup with almost no text. When
an operator runs the renderer (``pheasant_gtm.renderer``, its own container
with a browser, no credentials and an egress proxy that admits only public
addresses) and points ``PHEASANT_GTM_RENDERER_URL`` at it, a research run asks
it for such a page and hands the rendered HTML to the same isolated parser,
with the same quarantine, as a fetched page. Nothing else changes: without the
variable there is no renderer, and a shell page is recorded as a coverage gap
exactly as before.

This module is the host side only. It speaks HTTP to the renderer with a
bearer token, bounds what it accepts, and refuses a result that left the
requested host or that robots.txt would not have let GTM fetch itself.
"""

from __future__ import annotations

import http.client
import json
import os
import time
from collections.abc import Callable
from urllib.parse import urlsplit

from pheasant_gtm import telemetry
from pheasant_gtm.sources import _LIMIT, FetchError, _allowed, host, read_robots, root, url

RENDERER_URL = "PHEASANT_GTM_RENDERER_URL"
RENDERER_TOKEN = "PHEASANT_GTM_RENDERER_TOKEN"
# Above the renderer's own navigation budget (service.NAVIGATION_SECONDS plus
# settling), so a slow page is the renderer's refusal rather than a hung socket.
TIMEOUT_SECONDS = 45
_RESPONSE_LIMIT = _LIMIT + 65_536


class RenderError(FetchError):
    """The renderer could not produce this page. The fetched shell stands."""


Renderer = Callable[[str, dict[str, str]], tuple[str, str, str]]


def renderer() -> Renderer | None:
    """The configured renderer, or None when this region runs none."""
    address = os.environ.get(RENDERER_URL, "").strip()
    if not address:
        return None
    return lambda target, robots: render_page(target, robots, address=address)


def page_renderer() -> Callable[[str], tuple[str, str, str]] | None:
    """Pheasant's page renderer (`Extension.page_renderer`): web sources set to
    ``sync.fetch: rendered`` read a script-shell page through the same
    renderer, robots.txt and host rules GTM research uses. None without one."""
    render = renderer()
    if render is None:
        return None
    robots: dict[str, str] = {}

    def read(target: str) -> tuple[str, str, str]:
        read_robots(root(target), robots, time.monotonic() + 14)
        return render(target, robots)

    return read


def render_page(
    target: str, robots: dict[str, str], *, address: str, token: str | None = None
) -> tuple[str, str, str]:
    """Render ``target`` and return ``(final_url, content_type, html)`` like ``fetch``."""
    token = os.environ.get(RENDERER_TOKEN, "") if token is None else token
    if not token:
        telemetry.render_outcome("refused")
        raise RenderError(f"{RENDERER_TOKEN} is not set; the renderer refuses unsigned requests")
    cached = robots.get(root(target))
    if cached is None or not _allowed(cached, target):
        telemetry.render_outcome("refused")
        raise RenderError("robots.txt does not admit the requested page")
    try:
        final, html = _call(address, token, target, cached)
    except RenderError:
        telemetry.render_outcome("failed")
        raise
    try:
        final = url(final)
    except ValueError as exc:
        telemetry.render_outcome("refused")
        raise RenderError("renderer returned an invalid URL") from exc
    # A rendered page may navigate itself; only the host GTM asked about, and
    # only a path robots.txt admits, may stand in for the fetched page.
    if host(final) != host(target):
        telemetry.render_outcome("refused")
        raise RenderError("rendered page navigated to another host")
    cached = robots.get(root(final))
    if cached is None or not _allowed(cached, final):
        telemetry.render_outcome("refused")
        raise RenderError("robots.txt does not admit the rendered page")
    telemetry.render_outcome("rendered")
    return final, "text/html", html


def _call(address: str, token: str, target: str, robots: str) -> tuple[str, str]:
    parts = urlsplit(address.rstrip("/") + "/render/robots")
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise RenderError(f"{RENDERER_URL} must be an http(s) address")
    connection = (
        http.client.HTTPSConnection(parts.hostname, parts.port, timeout=TIMEOUT_SECONDS)
        if parts.scheme == "https"
        else http.client.HTTPConnection(parts.hostname, parts.port, timeout=TIMEOUT_SECONDS)
    )
    body = json.dumps({"url": target, "robots": robots}, ensure_ascii=False).encode("utf-8")
    try:
        connection.request(
            "POST",
            parts.path,
            body=body,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        payload = response.read(_RESPONSE_LIMIT + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise RenderError("renderer unreachable", retryable=True) from exc
    finally:
        connection.close()
    if len(payload) > _RESPONSE_LIMIT:
        raise RenderError("rendered page exceeded the byte limit")
    if response.status == 429:
        raise RenderError("renderer busy", retryable=True)
    if response.status != 200:
        details = _error_details(payload)
        reason = str(details.get("error", ""))[:200]
        raise RenderError(
            f"renderer refused the page (HTTP {response.status}): {reason}",
            status=429 if details.get("publisher_status") == 429 else None,
        )
    try:
        reply = json.loads(payload)
        final, html = reply["url"], reply["html"]
    except (KeyError, TypeError, ValueError) as exc:
        raise RenderError("invalid reply from the renderer") from exc
    if not isinstance(final, str) or not isinstance(html, str):
        raise RenderError("invalid reply from the renderer")
    if reply.get("robots_enforced") is not True:
        raise RenderError("renderer lacks the required robots policy")
    return final, html


def _error_details(payload: bytes) -> dict:
    try:
        details = json.loads(payload)
        return details if isinstance(details, dict) else {}
    except ValueError:
        return {}
