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
TIMEOUT_SECONDS = 45
_RESPONSE_LIMIT = _LIMIT + 65_536


class RenderError(FetchError): ...


Renderer = Callable[[str, dict[str, str]], tuple[str, str, str]]


def renderer() -> Renderer | None:
    address = os.environ.get(RENDERER_URL, "").strip()
    if not address:
        return None
    return lambda target, robots: render_page(target, robots, address=address)


def page_renderer() -> Callable[[str], tuple[str, str, str]] | None:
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
