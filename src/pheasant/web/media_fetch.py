from __future__ import annotations

import os
import shutil
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from pheasant.media.trouble import Later, Unreadable
from pheasant.security.url_policy import UrlPolicyError, metadata_address, require_public_urls

AGENT = "PheasantResearch/1.0"
MOST_HOPS = 5
PIECE = 1 << 20
SMALL = 4 << 20
ROBOTS_BYTES = 512 << 10


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


@dataclass
class Fetcher:
    allow_private: bool = False
    agent: str = AGENT
    timeout: float = 20.0
    robots: dict[str, RobotFileParser | None] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)

    def _open(self, url: str, method: str, more: dict[str, str]) -> Any:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or parts.username or parts.password:
            raise Unreadable("it is not a web address that can be read", "address")
        if self.allow_private:
            if metadata_address(parts.hostname or ""):
                raise Unreadable("it is not an address that can be read", "address")
        else:
            try:
                require_public_urls([url])
            except UrlPolicyError as exc:
                raise Unreadable("it is not a public address", "address") from exc
        request = urllib.request.Request(
            url, headers={"User-Agent": self.agent, **self.headers, **more}, method=method
        )
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            return opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            return exc
        except (OSError, ValueError) as exc:
            raise Later(f"{parts.hostname} did not answer", 600.0, "network") from exc

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self.robots:
            rules: RobotFileParser | None = RobotFileParser()
            address = f"{origin}/robots.txt"
            for _ in range(MOST_HOPS):
                try:
                    reply = self._open(address, "GET", {})
                except Later as exc:
                    if exc.code == "network":
                        raise
                    rules = None
                    break
                with reply:
                    status = reply.status if hasattr(reply, "status") else reply.code
                    moved = reply.headers.get("Location")
                    if status in {301, 302, 303, 307, 308} and moved:
                        address = urljoin(address, moved)
                        continue
                    if status == 200:
                        text = reply.read(ROBOTS_BYTES).decode("utf-8-sig", "replace")
                        rules.parse(text.splitlines())  # type: ignore[union-attr]
                    elif 400 <= status < 500 and status != 429:
                        rules.allow_all = True  # type: ignore[union-attr]
                    else:
                        rules = None
                    break
            self.robots[origin] = rules
        held = self.robots[origin]
        return held is not None and held.can_fetch(self.agent, url)

    def open(self, url: str, method: str = "GET", more: dict[str, str] | None = None) -> Any:
        address = url
        for _ in range(MOST_HOPS + 1):
            if not self.allowed(address):
                raise Unreadable("its site's robots.txt does not allow it", "robots")
            reply = self._open(address, method, more or {})
            status = reply.status if hasattr(reply, "status") else reply.code
            moved = reply.headers.get("Location")
            if status in {301, 302, 303, 307, 308} and moved:
                reply.close()
                address = urljoin(address, moved)
                continue
            if status in {200, 206}:
                reply.final_url = address
                return reply
            reply.close()
            if status in {429, 500, 502, 503, 504}:
                raise Later(f"its site is busy (HTTP {status})", 900.0, "busy")
            said = {401: "it needs a sign-in", 403: "its site refused", 404: "it is not there"}
            raise Unreadable(said.get(status, f"its site answered HTTP {status}"), f"http_{status}")
        raise Unreadable("it redirects too many times", "redirects")

    def look(self, url: str) -> dict[str, Any]:
        try:
            reply = self.open(url, "HEAD")
        except Unreadable as exc:
            if exc.code not in {"http_400", "http_403", "http_405", "http_501"}:
                raise
            reply = self.open(url, "GET", {"Range": "bytes=0-0"})
        with reply:
            headers = reply.headers
            total = str(headers.get("Content-Range") or "").rpartition("/")[2]
            size = total if total.isdigit() else headers.get("Content-Length")
            return {
                "url": reply.final_url,
                "mime_type": str(headers.get("Content-Type") or "").split(";")[0].strip().lower(),
                "size_bytes": int(size) if str(size or "").isdigit() else None,
                "etag": headers.get("ETag") or headers.get("Last-Modified"),
            }

    def small(self, url: str, most: int = SMALL) -> tuple[bytes, str]:
        with self.open(url) as reply:
            body = reply.read(most + 1)
            if len(body) > most:
                raise Unreadable("it is larger than the reading limit", "too_large")
            return body, reply.final_url

    def keep(
        self, url: str, folder: Path, name: str, most: int, alive: Callable[[], None] | None = None
    ) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / name
        partial = folder / f".{name}.{uuid.uuid4().hex}"
        started, taken = time.monotonic(), 0
        try:
            with self.open(url) as reply, partial.open("wb") as held:
                size = reply.headers.get("Content-Length")
                kind = str(reply.headers.get("Content-Type") or "").lower()
                if kind.startswith("text/html"):
                    raise Unreadable("the address gives a web page, not a media file", "not_media")
                if size and str(size).isdigit() and int(size) > most:
                    raise Unreadable(f"it is larger than {most >> 20:,} MB", "too_large")
                if shutil.disk_usage(folder).free < (int(size) if size else most) + (512 << 20):
                    raise Later("there is not enough disk space for a copy", 3600.0, "disk")
                while piece := reply.read(PIECE):
                    taken += len(piece)
                    if taken > most:
                        raise Unreadable(f"it is larger than {most >> 20:,} MB", "too_large")
                    if time.monotonic() - started > 3600:
                        raise Later("its site sends it too slowly", 3600.0, "slow")
                    held.write(piece)
                    if alive is not None:
                        alive()
                if size and str(size).isdigit() and taken < int(size):
                    raise Later("the download stopped early", 300.0, "network")
            os.replace(partial, target)
        except OSError as exc:
            raise Later("the download stopped early", 300.0, "network") from exc
        finally:
            partial.unlink(missing_ok=True)
        return target
