"""Discovery state for a public web collection, carried by its sync checkpoint."""

from __future__ import annotations

import gzip
import http.client
import ipaddress
import logging
import socket
import time
from html.parser import HTMLParser
from io import BytesIO
from threading import Lock
from urllib.parse import parse_qsl, quote, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree

from pheasant import cancel_scope
from pheasant.security.url_policy import _addresses, _is_public

logger = logging.getLogger(__name__)
USER_AGENT = "pheasant"
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
PAGE_ATTEMPTS = 250
SITEMAP_ATTEMPTS = 8
SITEMAP_TTL = 86400
ASSETS = frozenset(
    {
        ".avif",
        ".css",
        ".gif",
        ".ico",
        ".jpeg",
        ".jpg",
        ".js",
        ".json",
        ".map",
        ".mp3",
        ".mp4",
        ".png",
        ".svg",
        ".webp",
        ".woff",
        ".woff2",
        ".zip",
    }
)


def normalized(address: str, base: str = "") -> str:
    address = address.strip()
    if not address or len(address) > 2048 or any(ord(c) < 32 or c == "\\" for c in address):
        raise ValueError("Invalid crawl URL")
    parsed = urlsplit(urljoin(base, address))
    host = (parsed.hostname or "").rstrip(".").encode("idna").decode().lower()
    if (
        parsed.scheme not in {"http", "https"}
        or "." not in host
        or ":" in host
        or parsed.username is not None
        or parsed.port not in (None, 443 if parsed.scheme == "https" else 80)
    ):
        raise ValueError("A crawl requires a public HTTP(S) URL on a standard port")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("A crawl requires a DNS hostname")
    path = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = [
        part
        for part in parsed.query.split("&")
        if part
        and not any(
            key.lower().startswith("utm_") or key.lower() in {"fbclid", "gclid"}
            for key, _ in parse_qsl(part, keep_blank_values=True)
        )
    ]
    return urlunsplit(
        (parsed.scheme, host, path, quote("&".join(query), safe="=&%/+,:;?@!$'()*-._~"), "")
    )


def sitemap_locations(text: str):
    """Parse only the direct locations in a standard sitemap or sitemap index."""
    import re

    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", text, re.I):
        raise ValueError("Unsupported XML declaration")
    try:
        tree = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise ValueError("Malformed sitemap") from exc
    kind = tree.tag.rsplit("}", 1)[-1]
    entry_tag = {"sitemapindex": "sitemap", "urlset": "url"}.get(kind)
    if entry_tag is None:
        raise ValueError("Expected a sitemap")

    locations = (
        child.text
        for entry in tree
        if entry.tag.rsplit("}", 1)[-1] == entry_tag
        for child in entry
        if child.tag.rsplit("}", 1)[-1] == "loc" and child.text
    )
    return kind, locations


class Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hrefs: dict[str, None] = {}

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href and len(self.hrefs) < 5000:
                self.hrefs[href] = None


def _get(address: str, headers: dict, timeout: float) -> tuple[int, dict, bytes]:
    parts = urlsplit(address)
    host = parts.hostname
    addresses = _addresses(host)
    if not addresses or not all(_is_public(ip) for ip in addresses):
        raise ValueError(f"Crawl host has no public DNS answer: {host}")
    cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    connection = cls(host, timeout=timeout)
    deadline = time.monotonic() + timeout

    def connect(_address, _timeout, source_address=None):
        for ip in addresses:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                return socket.create_connection(
                    (str(ip), connection.port), remaining, source_address
                )
            except OSError:
                continue
        raise TimeoutError(f"Could not connect to crawl host {host}")

    connection._create_connection = connect
    path = parts.path + ("?" + parts.query if parts.query else "")
    try:
        connection.request("GET", path, headers={"User-Agent": USER_AGENT, **headers})
        response = connection.getresponse()
        metadata = dict(response.getheaders())
        if response.status != 200:
            return response.status, metadata, b""
        body = bytearray()
        while True:
            cancel_scope.check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Crawl response timed out: {host}")
            if connection.sock is not None:
                connection.sock.settimeout(remaining)
            chunk = response.read1(min(65536, MAX_RESPONSE_BYTES + 1 - len(body)))
            if not chunk:
                return response.status, metadata, bytes(body)
            body.extend(chunk)
            if len(body) > MAX_RESPONSE_BYTES:
                raise ValueError("Crawl response exceeded the byte limit")
    finally:
        connection.close()


class Crawl:
    def __init__(self, seeds, settings, previous):
        self.seeds = {normalized(seed) for seed in seeds}
        self.domains = {(urlsplit(seed).hostname or "").removeprefix("www.") for seed in self.seeds}
        self.depth = max(1, min(32, settings.crawl_depth))
        self.limit = max(1, min(100000, settings.crawl_max_urls))
        self.timeout = settings.request_timeout_seconds
        previous = previous or {}
        self.attempts = previous.get("attempts", {})
        self.pages = {
            address: depth
            for address, depth in previous.get("pages", {}).items()
            if self.contains(address) and depth <= self.depth and address not in self.seeds
        }
        self.maps = {
            address: at
            for address, at in previous.get("maps", {}).items()
            if self.contains(address)
        }
        self.robots = {}
        self.blocked = set()
        self.lock = Lock()

    def contains(self, address):
        host = urlsplit(address).hostname or ""
        return any(host == domain or host.endswith("." + domain) for domain in self.domains)

    def candidate(self, href, base):
        try:
            address = normalized(href, base)
        except ValueError:
            return None
        return address if self.contains(address) else None

    def add(self, href, base, depth):
        if depth > self.depth:
            return
        address = self.candidate(href, base)
        if not address or address in self.seeds:
            return
        path = urlsplit(address).path.lower()
        if any(path.endswith(suffix) for suffix in ASSETS) or path.endswith((".xml", ".xml.gz")):
            return
        with self.lock:
            if address in self.pages or len(self.pages) < self.limit:
                self.pages[address] = min(depth, self.pages.get(address, depth))

    def _robots(self, address):
        parts = urlsplit(address)
        origin = f"{parts.scheme}://{parts.netloc}"
        with self.lock:
            if origin in self.robots:
                return self.robots[origin]
            code, _, body = _get(origin + "/robots.txt", {}, self.timeout)
            if code != 200 and (code < 400 or code == 429 or code >= 500):
                raise ValueError(f"robots.txt returned HTTP {code}")
            parser = RobotFileParser()
            lines = body.decode("utf-8-sig", "replace").splitlines()
            parser.parse(lines)
            self.robots[origin] = body, parser
            if len(self.maps) < self.limit:
                self.maps.setdefault(origin + "/sitemap.xml", 0)
            for href in (parser.site_maps() or [])[:12]:
                sitemap = self.candidate(href, origin)
                if sitemap and len(self.maps) < self.limit:
                    self.maps.setdefault(sitemap, 0)
            return body, parser

    def robots_text(self, address):
        return self._robots(address)[0].decode("utf-8-sig", "replace")

    def fetch(self, address, pacer, *, etag=None, last_modified=None):
        address = normalized(address)
        headers = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        for _ in range(5):
            if not self.contains(address) or not self._robots(address)[1].can_fetch(
                USER_AGENT, address
            ):
                raise ValueError(f"Crawl policy disallows {address}")
            host = urlsplit(address).hostname
            with self.lock:
                if host in self.blocked:
                    raise ValueError(f"Crawl host rate limited this run: {host}")
            pacer.admit(address)
            status, raw_headers, content = _get(address, headers, self.timeout)
            meta = {key.lower(): value for key, value in raw_headers.items()}
            if status in {301, 302, 303, 307, 308} and meta.get("location"):
                address = normalized(meta["location"], address)
                headers = {}
                continue
            if status == 429:
                with self.lock:
                    self.blocked.add(host)
            if status not in {200, 304}:
                raise ValueError(f"HTTP {status}: {address}")
            return {
                "content": content,
                "url": address,
                "headers": raw_headers,
                "mime_type": meta.get("content-type", "").partition(";")[0].strip() or None,
                "etag": meta.get("etag"),
                "last_modified": meta.get("last-modified"),
                "not_modified": status == 304,
            }
        raise ValueError(f"Crawl redirect limit exceeded: {address}")

    def inventory(self, pacer):
        origins = {
            urlunsplit((*urlsplit(address)[:2], "", "", ""))
            for address in (*self.seeds, *self.pages)
        }
        now = time.time()
        for origin in sorted(origins):
            if len(self.maps) >= self.limit:
                break
            self.maps.setdefault(origin + "/sitemap.xml", 0)
        attempted = set()
        while len(attempted) < SITEMAP_ATTEMPTS:
            cancel_scope.check()
            current = min(
                (
                    address
                    for address, at in self.maps.items()
                    if address not in attempted and now - at >= SITEMAP_TTL
                ),
                key=lambda address: (self.maps[address], address),
                default=None,
            )
            if current is None:
                break
            attempted.add(current)
            try:
                page = self.fetch(current, pacer)
                body = page["content"]
                if body.startswith(b"\x1f\x8b"):
                    with gzip.GzipFile(fileobj=BytesIO(body)) as stream:
                        body = stream.read(MAX_RESPONSE_BYTES + 1)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise ValueError("Sitemap exceeded the byte limit")
                kind, locations = sitemap_locations(body.decode("utf-8-sig"))
                for href in locations:
                    if kind == "urlset":
                        self.add(href, page["url"], 1)
                    elif (child := self.candidate(href, page["url"])) and len(
                        self.maps
                    ) < self.limit:
                        self.maps.setdefault(child, 0)
            except (OSError, ValueError, http.client.HTTPException) as exc:
                logger.debug("Crawl sitemap %s skipped: %s", current, exc)
            self.maps[current] = now

    def discover(self, address, final, content):
        depth = self.pages.get(address, 0) + 1
        if depth <= self.depth:
            links = Links()
            links.feed(content.decode("utf-8", "replace"))
            for href in links.hrefs:
                self.add(href, final, depth)

    def checkpoint(self):
        return {"pages": self.pages, "maps": self.maps, "attempts": self.attempts}
