from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from pheasant.web import Getter, default_getter

MAX_REDIRECTS = 3
HTML_TYPES = ("text/html", "application/xhtml", "text/plain")


class PageRefused(RuntimeError): ...


@dataclass(frozen=True)
class Page:
    url: str
    title: str
    text: str
    read_at: float
    requested: str = ""

    @property
    def site(self) -> str:
        return urlsplit(self.url).hostname or ""


@dataclass
class PageReader:
    user_agent: str = "PheasantResearch/1.0"
    timeout: float = 10.0
    max_bytes: int = 2 * 1024 * 1024
    page_chars: int = 6000
    getter: Getter | None = None
    _robots: dict[str, RobotFileParser | None] = field(default_factory=dict)

    @classmethod
    def from_settings(cls, settings: Any, getter: Getter | None = None) -> PageReader:
        return cls(
            user_agent=str(settings.user_agent),
            timeout=float(settings.request_timeout_seconds),
            max_bytes=int(settings.max_page_bytes),
            page_chars=int(settings.page_chars),
            getter=getter,
        )

    def _get(self, url: str) -> tuple[int, dict, bytes]:
        getter = self.getter or default_getter()
        try:
            return getter(url, {"User-Agent": self.user_agent}, self.timeout)
        except (OSError, ValueError) as exc:
            raise PageRefused(f"could not be read ({_short(exc)})") from exc

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            try:
                status, _, body = self._get(origin + "/robots.txt")
            except PageRefused:
                self._robots[origin] = None
            else:
                if status == 200:
                    parser = RobotFileParser()
                    parser.parse(body.decode("utf-8-sig", "replace").splitlines())
                    self._robots[origin] = parser
                elif 400 <= status < 500 and status != 429:
                    parser = RobotFileParser()
                    parser.allow_all = True
                    self._robots[origin] = parser
                else:
                    self._robots[origin] = None
        parser = self._robots[origin]
        return parser is not None and parser.can_fetch(self.user_agent, url)

    def read(self, url: str) -> Page:
        from pheasant.sync.web_discovery import normalized

        try:
            address = normalized(url)
        except ValueError as exc:
            raise PageRefused("is not a public web address") from exc
        requested = address
        for _ in range(MAX_REDIRECTS + 1):
            if not self.allowed(address):
                raise PageRefused("its site's robots.txt does not allow it")
            status, meta, body = self._get(address)
            headers = {str(k).lower(): str(v) for k, v in (meta or {}).items()}
            if status in {301, 302, 303, 307, 308} and headers.get("location"):
                try:
                    address = normalized(headers["location"], address)
                except ValueError as exc:
                    raise PageRefused("redirects to an address that is not public") from exc
                continue
            if status != 200:
                raise PageRefused(f"answered HTTP {status}")
            return self._page(address, requested, headers, body)
        raise PageRefused("redirects too many times")

    def _page(self, address: str, requested: str, headers: dict, body: bytes) -> Page:
        from pheasant.ingestion.html_text import extract_html_text, looks_like_script_shell

        kind = headers.get("content-type", "text/html").split(";")[0].strip().lower()
        if kind and not kind.startswith(HTML_TYPES):
            raise PageRefused(f"is not a web page ({kind})")
        if len(body) > self.max_bytes:
            raise PageRefused("is larger than the reading limit")
        if kind.startswith("text/plain"):
            text = body.decode("utf-8", "replace")
        else:
            if looks_like_script_shell(body):
                raise PageRefused("shows no text without running its scripts")
            text = extract_html_text(body, strip_chrome=True)
        text = " ".join(text.split())
        if len(text) < 80:
            raise PageRefused("has almost no text")
        return Page(
            url=address,
            title=_title(body) or urlsplit(address).hostname or address,
            text=text[: self.page_chars],
            read_at=time.time(),
            requested=requested,
        )


def _title(body: bytes) -> str:
    import html
    import re

    match = re.search(rb"<title[^>]*>(.*?)</title>", body[:200_000], re.I | re.S)
    if not match:
        return ""
    return " ".join(html.unescape(match.group(1).decode("utf-8", "replace")).split())[:200]


def _short(exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    return text[:120]
