from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

from pheasant import cancel_scope
from pheasant.sync.connectors import (
    ConnectorItem,
    ConnectorPayload,
    ConnectorUnavailable,
    _safe_path,
)

BUNDLE_NAME = "llms-full.txt"
SEGMENT = 100

_FRONT_MATTER = re.compile(
    rb"^---[ \t]*\r?\n(?:(?!---)[^\n]*\n){0,12}?url:[ \t]*[\"']?([^\s\"']+)[^\n]*\n"
    rb"(?:(?!---)[^\n]*\n){0,12}?---[ \t]*\r?$",
    re.MULTILINE,
)
_TITLED = re.compile(
    rb"^# [^\n]+\n(?:[ \t\r]*\n){0,2}(?:Source|URL):[ \t]*(\S+)[ \t]*\r?$", re.MULTILINE
)
_RULED = re.compile(rb"^---[ \t]*\r?\n(?:[ \t\r]*\n){1,3}(?=# ([^\n]+))", re.MULTILINE)
_FENCE = re.compile(rb"^[ \t]*(`{3,}|~{3,})([^\n]*)$", re.MULTILINE)


class BundleUnreadable(RuntimeError): ...


@dataclass(frozen=True)
class Page:
    relative_path: str
    url: str
    sha256: str
    start: int = 0
    end: int = 0


def is_bundle(url: str) -> bool:
    return urlparse(url).path.rsplit("/", 1)[-1].lower() == BUNDLE_NAME


def served_html(response: dict[str, Any]) -> bool:
    mime = str(response.get("mime_type") or "").split(";", 1)[0].strip().lower()
    return mime in {"text/html", "application/xhtml+xml"}


def split(url: str, relative: str, content: bytes) -> list[Page]:
    marks = _addressed(url, content)
    if len(marks) < 2:
        marks = _ruled(url, content)
    if len(marks) < 2:
        return []
    if content[: marks[0][0]].strip():
        marks.insert(0, (0, url, "index"))
    else:
        marks[0] = (0, *marks[0][1:])
    ends = [start for start, _, _ in marks[1:]] + [len(content)]
    taken: set[str] = set()
    pages = []
    for (start, address, name), end in zip(marks, ends, strict=True):
        pages.append(
            Page(
                relative_path=_distinct(f"{relative}/{name}", taken),
                url=address,
                sha256=hashlib.sha256(content[start:end]).hexdigest(),
                start=start,
                end=end,
            )
        )
    return pages


def _addressed(url: str, content: bytes) -> list[tuple[int, str, str]]:
    host = urlparse(url).netloc.lower()
    marks = {}
    for pattern in (_FRONT_MATTER, _TITLED):
        for match in pattern.finditer(content):
            address = urljoin(url, match.group(1).decode("utf-8", "replace"))
            parsed = urlparse(address)
            if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() != host:
                continue
            path = _safe_path(unquote(parsed.path).strip("/")) or "home"
            marks[match.start()] = (match.start(), address, _short(path.removesuffix(".md")))
    return [marks[start] for start in sorted(marks)]


def _ruled(url: str, content: bytes) -> list[tuple[int, str, str]]:
    fenced = _fenced(content)
    marks = []
    position = 0
    for match in _RULED.finditer(content):
        while position < len(fenced) and fenced[position][1] <= match.start():
            position += 1
        if position < len(fenced) and fenced[position][0] < match.start():
            continue
        title = match.group(1).decode("utf-8", "replace").lower()
        name = re.sub(r"[^a-z0-9]+", "-", title).strip("-") or "page"
        marks.append((match.end(), url, _short(name)))
    return marks


def _fenced(content: bytes) -> list[tuple[int, int]]:
    spans = []
    opened: tuple[int, bytes] | None = None
    for match in _FENCE.finditer(content):
        fence, info = match.group(1), match.group(2).strip()
        if opened is None:
            opened = (match.start(), fence)
        elif fence[:1] == opened[1][:1] and len(fence) >= len(opened[1]):
            spans.append((opened[0], match.end()))
            opened = (match.start(), fence) if info else None
    return spans


def _short(path: str) -> str:
    return "/".join(
        part
        if len(part) <= SEGMENT
        else f"{part[: SEGMENT - 9]}-{hashlib.sha256(part.encode()).hexdigest()[:8]}"
        for part in path.split("/")
    )


def _distinct(stem: str, taken: set[str]) -> str:
    candidate, count = f"{stem}.md", 1
    while candidate.lower() in taken:
        count += 1
        candidate = f"{stem}-{count}.md"
    taken.add(candidate.lower())
    return candidate


def items(bundle: str, pages: list[Page]) -> list[ConnectorItem]:
    return [
        ConnectorItem(
            identity=f"web:{bundle}#{page.relative_path}",
            relative_path=page.relative_path,
            uri=page.url,
            mime_type="text/markdown",
            sha256=page.sha256,
            metadata={"url": page.url, "bundle": bundle},
        )
        for page in pages
    ]


def remembered(cursor: dict[str, Any] | None, url: str) -> list[Page]:
    held = ((cursor or {}).get("bundles") or {}).get(url) or []
    return [Page(path, address, digest) for path, address, digest in held]


def recorded(pages: list[Page]) -> list[list[str]]:
    return [[page.relative_path, page.url, page.sha256] for page in pages]


def refuse_shrunk(url: str, known: list[Page], found: list[Page]) -> None:
    if len(found) * 2 < len(known):
        raise BundleUnreadable(
            f"{url} now holds {len(found)} pages and held {len(known)}; keeping what is "
            "indexed. If the site really shrank, run a full sync."
        )


class Bundles:
    def __init__(self, connector: Any) -> None:
        self._connector = connector
        self._lock = threading.Lock()
        self._pages: dict[str, list[Page]] = {}
        self._entries: dict[str, dict[str, Any]] = {}
        self._contents: dict[str, bytes] = {}
        self._failed: dict[str, Exception] = {}
        self._whole: dict[str, dict[str, Any]] = {}
        self._paths: dict[str, str] = {}
        self._by_path: dict[str, dict[str, Page]] = {}

    def list(self, item: ConnectorItem) -> list[ConnectorItem]:
        url = item.uri
        connector = self._connector
        self._paths[url] = item.relative_path
        cursor = (connector.get_checkpoint() or {}).get("cursor") or {}
        known = remembered(cursor, url)
        cached = ((cursor.get("validators") or {}).get(url) or {}) if known else {}
        if known and not connector._due(cached):
            connector.deferred += 1
            return self._keep(url, known, cached)
        connector.revalidated += 1
        incremental = connector.sync_mode == "incremental"
        try:
            response = connector._fetch_page(url, cached if incremental else {})
            if response.get("not_modified"):
                entry = connector._schedule(cached, changed=False, max_age=None)
                return self._keep(url, known, {**cached, **entry, "status": 304})
            content = response["content"]
            pages = [] if served_html(response) else split(url, item.relative_path, content)
            if incremental:
                refuse_shrunk(url, known, pages)
        except (ConnectorUnavailable, cancel_scope.Stopped):
            raise
        except Exception as exc:  # noqa: BLE001 - one unreadable bundle keeps what it held
            self._failed[url] = exc
            return [item, *self._keep(url, known, cached)]
        if not pages:
            self._whole[url] = response
            return [item]
        self._contents[url] = content
        return self._keep(url, pages, connector._entry(cached, response))

    def _keep(self, url: str, pages: list[Page], entry: dict[str, Any]) -> list[ConnectorItem]:
        if pages:
            self._pages[url] = pages
            self._entries[url] = entry
        return items(url, pages)

    def whole(self, url: str) -> dict[str, Any] | None:
        if url in self._failed:
            raise self._failed[url]
        return self._whole.pop(url, None)

    def read(self, item: ConnectorItem) -> ConnectorPayload:
        url = item.metadata["bundle"]
        if url in self._failed:
            raise self._failed[url]
        with self._lock:
            if url not in self._contents:
                content = self._connector._fetch_page(url, {})["content"]
                self._pages[url] = split(url, self._paths[url], content)
                self._contents[url] = content
            if url not in self._by_path:
                self._by_path[url] = {page.relative_path: page for page in self._pages[url]}
        page = self._by_path[url].get(item.relative_path)
        if page is None:
            raise BundleUnreadable(f"{item.relative_path} is no longer in {url}")
        content = self._contents[url][page.start : page.end]
        return ConnectorPayload(
            item=item,
            content=content,
            mime_type="text/markdown",
            size_bytes=len(content),
            sha256=page.sha256,
            mtime=self._entries.get(url, {}).get("last_modified"),
            metadata={"url": page.url, "bundle": url},
        )

    def checkpoint(self, unfinished: set[str]) -> tuple[dict[str, Any], dict[str, Any]]:
        cursor = (self._connector.get_checkpoint() or {}).get("cursor") or {}
        validators, held = {}, {}
        for url in self._paths:
            if url in unfinished:
                before = remembered(cursor, url)
                entry = (cursor.get("validators") or {}).get(url)
            else:
                before, entry = self._pages.get(url) or [], self._entries.get(url)
            if before and entry:
                held[url], validators[url] = recorded(before), entry
        return held, validators
