"""Bounded public reads and structured source adapters."""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import threading
import time
import zlib
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from html import unescape
from io import BytesIO
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup

from pheasant.security.url_policy import _addresses, _is_public
from pheasant_gtm import crawl
from pheasant_gtm.catalog import MAX_RESEARCH_LIMIT, Kind, now_iso
from pheasant_gtm.guard import suspicious
from pheasant_gtm.robots import ROBOTS_LIMIT
from pheasant_gtm.robots import USER_AGENT as _USER_AGENT
from pheasant_gtm.robots import allowed as _allowed
from pheasant_gtm.runtime import parse_in_sandbox
from pheasant_gtm.technology import technical_link, website_markers

_LIMIT = 3_000_000
_LINK_LIMIT = MAX_RESEARCH_LIMIT * 2
_REDIRECTS = {301, 302, 303, 307, 308}
_TRACKING = {"fbclid", "gclid", "mc_cid", "mc_eid"}
_ATS = {
    "boards.greenhouse.io": "greenhouse",
    "job-boards.greenhouse.io": "greenhouse",
    "jobs.lever.co": "lever",
    "jobs.eu.lever.co": "lever_eu",
    "jobs.ashbyhq.com": "ashby",
    "apply.workable.com": "workable",
}
_ATS_API = {
    "boards-api.greenhouse.io": "greenhouse",
    "api.lever.co": "lever",
    "api.eu.lever.co": "lever_eu",
    "api.ashbyhq.com": "ashby",
    "www.workable.com": "workable",
}


class FetchError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        retry_after: float | None = None,
        status: int | None = None,
        publisher_url: str | None = None,
    ):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after
        self.status = status
        self.publisher_url = publisher_url


class ResponseTooLarge(FetchError):
    """This publisher needs a more selective endpoint."""


def url(value: str, base: str | None = None) -> str:
    value = value.strip()
    if not value or len(value) > 2048 or any(ord(ch) < 32 or ch == "\\" for ch in value):
        raise ValueError("invalid web URL")
    if base:
        value = urljoin(base, value)
    elif "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.port not in (None, 443 if parts.scheme == "https" else 80)
    ):
        raise ValueError("only public HTTP and HTTPS URLs on standard ports are supported")
    host = parts.hostname.rstrip(".").encode("idna").decode("ascii").lower()
    if "." not in host or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host):
        raise ValueError("expected a public DNS hostname or IPv4 address")
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = "&".join(
        segment
        for segment in parts.query.split("&")
        if segment
        and not any(
            key.lower().startswith("utm_") or key.lower() in _TRACKING
            for key, _ in parse_qsl(segment, keep_blank_values=True)
        )
    )
    return urlunsplit((parts.scheme, host, path, quote(query, safe="=&%/+,:;?@!$'()*-._~"), ""))


def host(value: str) -> str:
    return (urlsplit(value).hostname or "").removeprefix("www.")


def same_site(value: str, website: str) -> bool:
    site = host(website)
    return bool(site) and (host(value) == site or host(value).endswith("." + site))


def root(value: str) -> str:
    parts = urlsplit(value)
    return urlunsplit((parts.scheme, parts.netloc, "/", "", ""))


def _decode_content(data: bytes, encoding: str) -> bytes:
    encoding = encoding.strip().casefold()
    if encoding in {"", "identity"}:
        return data
    try:
        if encoding == "gzip":
            with gzip.GzipFile(fileobj=BytesIO(data)) as stream:
                decoded = stream.read(_LIMIT + 1)
        elif encoding == "deflate":
            stream = zlib.decompressobj()
            decoded = stream.decompress(data, _LIMIT + 1)
            if len(decoded) <= _LIMIT and (not stream.eof or stream.unused_data):
                raise FetchError("invalid deflate response")
        else:
            raise FetchError("response used unsupported content encoding")
    except (OSError, EOFError, zlib.error) as exc:
        raise FetchError("invalid compressed response") from exc
    if len(decoded) > _LIMIT:
        raise ResponseTooLarge("decoded response exceeded the byte limit")
    return decoded


_HOST_INTERVAL = "PHEASANT_GTM_HOST_INTERVAL"
_HOST_LOCK = threading.Lock()
_HOST_NEXT: dict[str, float] = {}


def _host_gap() -> float:
    try:
        return min(5.0, max(0.0, float(os.environ.get(_HOST_INTERVAL, "0.25"))))
    except ValueError:
        return 0.25


def _pace(name: str | None, deadline: float) -> None:
    """Space requests to one host across every company researched at once.

    Companies are researched in parallel, and several of them can share a
    host (a job board, a registry, a CDN). Each run already backs off a host
    that rate-limits it; this keeps parallel runs from arriving together.
    """
    gap = _host_gap()
    if not gap or not name:
        return
    with _HOST_LOCK:
        now = time.monotonic()
        start = max(now, _HOST_NEXT.get(name, 0.0))
        if start >= deadline:
            raise FetchError("fetch time budget exhausted", retryable=True)
        _HOST_NEXT[name] = start + gap
        if len(_HOST_NEXT) > 4096:
            for key in [key for key, value in _HOST_NEXT.items() if value < now]:
                _HOST_NEXT.pop(key, None)
    if start > now:
        time.sleep(start - now)


def _request(target: str, deadline: float, headers: dict | None = None) -> tuple[int, dict, bytes]:
    parts = urlsplit(target)
    name = parts.hostname
    _pace(name, deadline)
    addresses = _addresses(name)
    if not addresses:
        raise FetchError("DNS resolution failed", retryable=True)
    if not all(_is_public(address) for address in addresses):
        raise FetchError("host resolved to a non-public address")
    timeout = deadline - time.monotonic()
    if timeout <= 0:
        raise FetchError("fetch time budget exhausted", retryable=True)
    connection = (
        http.client.HTTPSConnection(name, timeout=timeout, context=ssl.create_default_context())
        if parts.scheme == "https"
        else http.client.HTTPConnection(name, timeout=timeout)
    )

    # Pin each connection to the validated DNS answers while retaining Host and TLS SNI.
    def connect(_address, timeout, source_address=None):
        last = None
        for address in addresses:
            remaining = min(timeout, deadline - time.monotonic())
            if remaining <= 0:
                break
            try:
                return socket.create_connection(
                    (str(address), connection.port), remaining, source_address
                )
            except OSError as exc:
                last = exc
        raise last or TimeoutError("connection time budget exhausted")

    connection._create_connection = connect
    path = parts.path + ("?" + parts.query if parts.query else "")
    try:
        connection.request(
            "GET",
            path,
            headers={
                "User-Agent": _USER_AGENT,
                "Accept-Encoding": "gzip, deflate",
                **(headers or {}),
            },
        )
        response = connection.getresponse()
        metadata = dict((k.lower(), v) for k, v in response.getheaders())
        if response.status != 200:
            return response.status, metadata, b""
        data = bytearray()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FetchError("fetch time budget exhausted", retryable=True)
            if connection.sock is not None:
                connection.sock.settimeout(remaining)
            chunk = response.read1(min(65536, _LIMIT + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > _LIMIT:
                raise ResponseTooLarge("response exceeded the byte limit")
        decoded = _decode_content(bytes(data), metadata.get("content-encoding", ""))
        return response.status, metadata, decoded
    except ssl.SSLCertVerificationError as exc:
        raise FetchError("TLS certificate verification failed") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise FetchError("network read failed", retryable=True) from exc
    finally:
        connection.close()


def fetch(
    target: str,
    robots_cache: dict[str, str],
    *,
    allowed_site: str | None = None,
    accept: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[str, str, str]:
    """Read one public page robots.txt admits, following same-site redirects.

    ``headers`` are sent with the page request (not with robots.txt): the
    workflow's careful reading of a host that refused it (``workflow._careful``).
    """
    deadline = time.monotonic() + 14
    extra = {**(headers or {}), **({"Accept": accept} if accept else {})}
    for _ in range(5):
        if allowed_site is not None and not same_site(target, allowed_site):
            raise FetchError("redirect left the verified company site")
        base = root(target)
        if base not in robots_cache:
            robots_url = url("/robots.txt", base)
            for _redirect in range(3):
                code, metadata, body = _request(robots_url, deadline)
                if code not in _REDIRECTS or not metadata.get("location"):
                    break
                destination = url(metadata["location"], robots_url)
                if host(destination) != host(base):
                    break
                robots_url = destination
            if code == 200:
                robots_cache[base] = body[:ROBOTS_LIMIT].decode("utf-8-sig", errors="replace")
            elif 400 <= code < 500 and code != 429:
                # RFC 9309 2.3.1.3: an unavailable robots.txt (any 4xx, 401 and
                # 403 included) means no rules. A bot wall answering 403 for
                # robots.txt says nothing about the pages; if it blocks them
                # too, each page fetch is refused on its own.
                robots_cache[base] = ""
            else:
                raise _http_error(
                    code, metadata, message="robots.txt unavailable", publisher_url=robots_url
                )
        if not _allowed(robots_cache[base], target):
            raise FetchError("robots.txt disallows this page")
        code, metadata, body = (
            _request(target, deadline, extra) if extra else _request(target, deadline)
        )
        if code in _REDIRECTS and metadata.get("location"):
            target = url(metadata["location"], target)
            continue
        if code != 200:
            raise _http_error(code, metadata, publisher_url=target)
        content = metadata.get("content-type", "").lower()
        if urlsplit(target).path.casefold().endswith(".xml.gz"):
            if body.startswith(b"\x1f\x8b"):
                body = _decode_content(body, "gzip")
            if body.lstrip().startswith(b"<"):
                content = "application/xml"
        if content and not any(
            x in content for x in ("html", "xml", "json", "text/plain", "rss", "atom")
        ):
            raise FetchError("unsupported content type")
        charset = re.search(r"charset\s*=\s*([a-z0-9_-]+)", content)
        encoding = charset[1] if charset else "utf-8-sig"
        try:
            decoded = body.decode(encoding, errors="replace")
        except LookupError:
            decoded = body.decode("utf-8-sig", errors="replace")
        if not plausible_prose(decoded[:16384]):
            raise FetchError("response contains binary data instead of page text")
        return target, content, decoded
    raise FetchError("redirect limit exceeded")


def _http_error(
    code: int, headers: dict, *, message: str | None = None, publisher_url: str | None = None
) -> FetchError:
    retry_after = None
    if value := headers.get("retry-after"):
        with contextlib.suppress(ValueError, TypeError, OverflowError, IndexError):
            retry_after = (
                float(int(value))
                if value.isascii() and value.isdecimal()
                else (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
            )
    retryable = code in {408, 425} or code >= 500
    if code == 429 and retry_after is None:
        retry_after = 10.0
    return FetchError(
        message or f"HTTP {code}",
        retryable=retryable,
        retry_after=retry_after,
        status=code,
        publisher_url=publisher_url,
    )


def clean(text: object, limit: int = 12000) -> str:
    return " ".join(str(text or "").split()).replace("\x00", "")[:limit]


def plausible_prose(text: str) -> bool:
    corrupt = sum(ch == "\ufffd" or (ord(ch) < 32 and ch not in "\t\r\n\f") for ch in text)
    return corrupt <= max(3, len(text) // 100)


def date_value(value: object) -> str | None:
    if isinstance(value, str):
        with contextlib.suppress(ValueError):
            return date.fromisoformat(value[:10]).isoformat()
        with contextlib.suppress(ValueError, TypeError, OverflowError):
            return parsedate_to_datetime(value).date().isoformat()
    return None


@dataclass
class Document:
    url: str
    title: str
    kind: Kind
    text: str
    published: str | None = None
    fetched_at: str = field(default_factory=now_iso)
    records: list[dict] = field(default_factory=list)
    links: list[list[str]] = field(default_factory=list)
    attributed: bool = False
    origin: str = ""
    expires: str | None = None
    active_board: bool = False
    content_sha256: str = ""
    quarantined: bool = False
    embedded_jobs: list[dict] = field(default_factory=list)
    data_links: list[str] = field(default_factory=list)
    acquisition: str = "page"
    acquired_from: str | None = None
    script_shell: bool = False
    web_technologies: list[str] = field(default_factory=list)
    job_id: str | None = None
    apply_url: str | None = None
    ats: str | None = None
    employer: str | None = None
    posting_data_url: str | None = None
    # Names read off logo images: a partner or platform banner is often
    # pictures with no text at all.
    logos: list[str] = field(default_factory=list)

    def dump(self) -> dict:
        return asdict(self)

    @classmethod
    def from_parser(cls, packet: dict, *, target: str | None = None) -> Document:
        doc = cls(**packet)
        if doc.kind not in {"official", "jobs", "news", "filing", "external"}:
            raise ValueError("unexpected source kind from parser")
        if doc.url != url(doc.url) or (target is not None and doc.url != target):
            raise ValueError("unexpected source URL from parser")
        doc.attributed, doc.origin, doc.fetched_at = False, "", now_iso()
        return doc

    def screened(self) -> Document:
        values = (
            self.title,
            self.text,
            json.dumps(self.records, ensure_ascii=False),
            json.dumps(self.links, ensure_ascii=False),
            json.dumps(self.embedded_jobs, ensure_ascii=False),
            json.dumps(self.data_links, ensure_ascii=False),
            self.job_id or "",
            self.apply_url or "",
            self.employer or "",
            self.posting_data_url or "",
            json.dumps(self.logos, ensure_ascii=False),
        )
        if any(suspicious(value) for value in values):
            return Document(
                self.url,
                "",
                self.kind,
                "",
                content_sha256=self.content_sha256,
                quarantined=True,
            )
        return self


def _json_nodes(payload: object, level: int = 0):
    if level > 10:
        return
    if isinstance(payload, list):
        for entry in payload[:150]:
            yield from _json_nodes(entry, level + 1)
    elif isinstance(payload, dict):
        if "@type" in payload:
            yield payload
        for entry in ("@graph", "mainEntity"):
            if entry in payload:
                yield from _json_nodes(payload[entry], level + 1)


def node_types(node: dict) -> set[str]:
    value = node.get("@type")
    return {
        str(item).rsplit("/", 1)[-1] for item in (value if isinstance(value, list) else [value])
    }


def _microdata_job(soup: BeautifulSoup) -> dict | None:
    scopes = soup.find_all(
        attrs={
            "itemscope": True,
            "itemtype": re.compile(r"(?:^|\s)https?://schema\.org/JobPosting(?:\s|$)"),
        },
        limit=2,
    )
    if len(scopes) != 1:
        return None
    scope = scopes[0]
    properties = {}
    for tag in scope.find_all(attrs={"itemprop": True}, limit=80):
        if tag.find_parent(attrs={"itemscope": True}) is not scope:
            continue
        for key in tag["itemprop"].split():
            if key in {"title", "description"}:
                value = clean(tag.get_text(" ", strip=True), 1_300)
            elif key in {"datePosted", "validThrough"}:
                value = date_value(tag.get("datetime") or tag.get("content") or tag.get_text())
            else:
                continue
            if value:
                properties.setdefault(key, value)
    description = properties.pop("description", None)
    if not properties.get("title") or not description:
        return None
    return {"@type": "JobPosting", **properties}


def _link(candidates: dict[str, str], value: object, label: object, base: str) -> None:
    if isinstance(value, str):
        with contextlib.suppress(ValueError):
            target = url(value, base)
            if target not in candidates:
                candidates[target] = clean(label, 180)


def topic(target: str, label: str = "") -> str | None:
    path = urlsplit(target).path.lower() + " " + label.lower()
    for kind, words in (
        (
            "filing",
            (
                "investor",
                "annual-report",
                "annual report",
                "10-k",
                "financials",
                "regulatory filings",
            ),
        ),
        ("jobs", ("career", "job", "hiring", "vacanc", "open positions")),
        ("news", ("news", "press", "blog", "insight", "announcement")),
        (
            "official",
            (
                "about",
                "company",
                "contact",
                "support",
                "solution",
                "product",
                "customer",
                "service",
                "technology",
            ),
        ),
    ):
        if any(re.search(r"\b" + word, path) for word in words):
            return kind
    if re.search(r"/(?:app|apps|docs|documentation)(?:/|$)", urlsplit(target).path, re.I):
        return "official"
    if technical_link(urlsplit(target).path, label):
        return "official"
    return None


def _job_records(payload: object, target: str, limit: int) -> list[dict]:
    """Walk bounded inert application data and project only job-shaped records."""
    pending = [(payload, False, 0)]
    rows = {}
    for _ in range(6000):
        if not pending or len(rows) >= limit:
            break
        node, job_list, depth = pending.pop()
        if depth > 16:
            continue
        if isinstance(node, list):
            pending.extend((value, job_list, depth + 1) for value in reversed(node[:100]))
        elif isinstance(node, dict):
            typed = node.get("@type")
            if typed == "JobPosting" or job_list:
                title, address = node.get("title"), node.get("url") or node.get("absolute_url")
                description = node.get("description") or node.get("content")
                if all(
                    isinstance(value, str) and value.strip()
                    for value in (title, address, description)
                ):
                    with contextlib.suppress(ValueError):
                        address = url(address, target)
                        if same_site(address, target):
                            rows.setdefault(
                                address,
                                {
                                    "url": address,
                                    "title": clean(title, 220),
                                    "text": _job_text(description[:9000], 2600),
                                    "published": date_value(node.get("datePosted")),
                                    "expires": date_value(node.get("validThrough")),
                                    **job_metadata(node, target),
                                },
                            )
            pending.extend(
                (
                    value,
                    key in {"jobs", "jobPostings", "postings"}
                    or job_list
                    and key in {"data", "items", "nodes", "results"},
                    depth + 1,
                )
                for key, value in reversed(list(node.items())[:96])
                if isinstance(value, (list, dict))
            )
    return list(rows.values())


def _job_text(markup: str, limit: int = 12000) -> str:
    snippet = BeautifulSoup(markup[:18000], "html.parser")
    for tag in snippet.find_all(lambda node: node.name in {"script", "style"} or _hidden(node)):
        if tag.attrs is not None:
            tag.decompose()
    return clean(snippet.get_text(" "), limit)


def ats_platform(address: str | None) -> str | None:
    if not address:
        return None
    name = urlsplit(address).hostname or ""
    for domain, provider in (
        ("ultipro.com", "UKG Pro"),
        ("myworkdayjobs.com", "Workday"),
        ("oraclecloud.com", "Oracle Recruiting"),
        ("successfactors.com", "SAP SuccessFactors"),
        ("successfactors.eu", "SAP SuccessFactors"),
        ("eightfold.ai", "Eightfold"),
        ("greenhouse.io", "Greenhouse"),
        ("lever.co", "Lever"),
        ("ashbyhq.com", "Ashby"),
        ("workable.com", "Workable"),
        ("smartrecruiters.com", "SmartRecruiters"),
        ("icims.com", "iCIMS"),
        ("taleo.net", "Oracle Taleo"),
        ("jobvite.com", "Jobvite"),
        ("phenompeople.com", "Phenom"),
        ("paycomonline.net", "Paycom"),
        ("recruiting.paylocity.com", "Paylocity"),
        ("bamboohr.com", "BambooHR"),
    ):
        if name == domain or name.endswith("." + domain):
            return provider
    return None


def job_metadata(node: dict, target: str, apply_link: str | None = None) -> dict:
    identity = (
        node.get("identifier")
        or node.get("reqId")
        or node.get("reqid")
        or node.get("jobReqId")
        or node.get("id")
        or node.get("guid")
    )
    if isinstance(identity, dict):
        identity = identity.get("value")
    employer = node.get("hiringOrganization") or node.get("company_exact") or node.get("company")
    if isinstance(employer, dict):
        employer = employer.get("name")
    apply = node.get("apply_info")
    if isinstance(apply, dict):
        apply = apply.get("url") or apply.get("apply_url")
    if not isinstance(apply, str) or not apply.startswith(("http://", "https://")):
        apply = None
    apply_links: dict[str, str] = {}
    _link(
        apply_links,
        node.get("applyUrl")
        or node.get("apply_url")
        or node.get("application_url")
        or apply
        or apply_link
        or (node.get("link") if "company_exact" in node else None),
        "",
        target,
    )
    apply = next(iter(apply_links), None)
    return {
        "job_id": clean(identity, 220) if type(identity) in {int, str} else None,
        "employer": clean(employer, 220) if isinstance(employer, str) else None,
        "apply_url": apply,
        "ats": ats_platform(apply) or ats_platform(target),
    }


def microsite_job_data(address: str) -> str | None:
    """A public detail URL of the form /location/title/GUID/job/."""
    if identifier := crawl.microsite_job_id(address):
        return url(f"/data/{identifier}.json", address)
    return None


def directemployers_job_data(address: str) -> str | None:
    """The publisher's public job asset is scoped to the requesting job host."""
    if identifier := crawl.microsite_job_id(address):
        folder = (urlsplit(address).hostname or "").replace(".", "-")
        return f"https://microsites.dejobs.org/{folder}/data/{identifier.upper()}.json"
    return None


def posting_data(target: str, body: str) -> dict | None:
    packet = json.loads(body)
    for node in (packet, *_json_nodes(packet)):
        if not isinstance(node, dict):
            continue
        for record in (node, node.get("jobPostingInfo"), node.get("job")):
            if not isinstance(record, dict):
                continue
            raw = (
                record.get("html_description")
                or record.get("description")
                or record.get("jobDescription")
                or record.get("jobdescription")
                or record.get("content")
            )
            title = (
                record.get("title_exact")
                or record.get("title")
                or record.get("jobTitle")
                or record.get("jobtitle")
            )
            if isinstance(raw, str) and isinstance(title, str) and raw.strip() and title.strip():
                return (
                    Document(
                        target,
                        clean(title, 220),
                        "jobs",
                        _job_text(raw),
                        date_value(
                            record.get("datePosted")
                            or record.get("datePublished")
                            or record.get("date_added")
                        ),
                        expires=date_value(record.get("validThrough")),
                        content_sha256=hashlib.sha256(body.encode()).hexdigest(),
                        acquisition="posting_json",
                        **job_metadata(record, target),
                    )
                    .screened()
                    .dump()
                )
    return None


def parse(
    target: str, content_type: str, body: str, kind: Kind, *, embedded: bool = True
) -> Document:
    digest = hashlib.sha256(body.encode()).hexdigest()
    if "json" in content_type:
        packet = json.loads(body) if embedded else None
        jobs = _job_records(packet, target, 30)
        links: dict[str, str] = {}
        if isinstance(packet, dict):
            for container in (packet, packet.get("links"), packet.get("pagination")):
                if isinstance(container, dict):
                    _link(links, container.get("next"), "", target)
        return Document(
            target,
            "Structured data",
            kind,
            "",
            content_sha256=digest,
            embedded_jobs=jobs,
            data_links=[link for link in links if same_site(link, target)],
        ).screened()
    if (
        "xml" in content_type
        or "rss" in content_type
        or "atom" in content_type
        or body.lstrip().startswith(("<?xml", "<urlset", "<sitemapindex", "<rss", "<feed"))
    ):
        return _feed(target, body, kind).screened()
    soup = BeautifulSoup(body, "html.parser")
    has_script = soup.find("script", src=True) is not None
    for element in soup.find_all(_hidden):
        if element.attrs is not None:
            element.decompose()
    records: list[dict] = []
    embedded_jobs: list[dict] = []
    record_bytes = 0
    acquisition = "page"
    links: dict[str, str] = {}
    posting_data_url = None
    for script in soup.find_all("script", type="application/ld+json", limit=24):
        try:
            packet = json.loads(script.string or script.get_text())
            for node in _json_nodes(packet):
                size = len(json.dumps(node))
                if size <= 12000 and size + record_bytes <= 40000:
                    records.append(node)
                    record_bytes += size
                if len(records) >= 40:
                    break
        except (ValueError, RecursionError):
            continue
        if len(records) >= 40:
            break
    if len(records) < 40 and not any("JobPosting" in node_types(node) for node in records):
        posting = _microdata_job(soup)
        if posting and record_bytes + len(json.dumps(posting)) <= 40000:
            records.append(posting)
            acquisition = "html_microdata"
    if embedded:
        if kind == "jobs" and (endpoint := directemployers_job_data(target)):
            folder = urlsplit(endpoint).path.split("/")[1]
            for script in soup.find_all("script", src=False, limit=16):
                state = script.string or ""
                if (
                    len(state) < 32000
                    and "window.__NUXT__" in state
                    and re.search(
                        r'["\']job-folder["\']\s*:\s*["\']' + re.escape(folder) + r'["\']', state
                    )
                ):
                    posting_data_url = endpoint
                    break
        for script in soup.find_all("script", type="application/json", limit=8):
            data = script.string or ""
            if not data or len(data) > 1_500_000 or len(embedded_jobs) >= 30:
                continue
            with contextlib.suppress(ValueError, RecursionError):
                embedded_jobs.extend(
                    _job_records(json.loads(data), target, 30 - len(embedded_jobs))
                )
    published = expires = None
    posting = None
    for node in records:
        types = node_types(node)
        if "JobPosting" in types:
            kind = "jobs"
            posting = node
            published = date_value(node.get("datePosted"))
            expires = date_value(node.get("validThrough"))
            break
        if types.intersection({"Article", "NewsArticle", "BlogPosting", "TechArticle"}):
            kind = "filing" if kind == "filing" else "news"
            published = published or date_value(node.get("datePublished"))
    meta = {
        tag.get("property") or tag.get("name"): clean(tag.get("content"), 1500)
        for tag in soup.find_all("meta", limit=100)
    }
    published = published or date_value(meta.get("article:published_time"))
    marked_date = soup.find("time", itemprop="datePublished")
    if marked_date and kind == "news":
        published = published or date_value(marked_date.get("datetime"))
    data_links: dict[str, str] = {}
    apply_link = None
    markers = website_markers(
        [
            value
            for tag in soup.find_all(["script", "link", "iframe", "div", "meta"], limit=750)
            for value in (
                tag.get("src"),
                tag.get("href"),
                tag.get("id"),
                tag.get("content") if tag.get("name") == "generator" else None,
            )
            if isinstance(value, str)
        ]
        # Tag managers and pixels usually install through an inline snippet,
        # and a CMS's asset paths are most visible on images.
        + [
            script.string[:4000]
            for script in soup.find_all("script", src=False, limit=60)
            if isinstance(script.string, str) and script.string.strip()
        ]
        + [
            image["src"]
            for image in soup.find_all("img", src=True, limit=120)
            if isinstance(image.get("src"), str)
        ]
    )
    for tag in soup.find_all(["a", "iframe", "link"], limit=1000):
        label = tag.get_text(" ", strip=True)
        if posting is not None and tag.name == "a" and apply_link is None:
            href = tag.get("href")
            if isinstance(href, str) and re.match(r"^apply(?:\b|$)", label, re.I):
                apply_link = href
        if (
            embedded
            and (
                (tag.name == "iframe" and kind == "jobs")
                or (
                    tag.name == "link"
                    and "alternate" in tag.get("rel", [])
                    and tag.get("type") == "application/json"
                )
            )
            and len(data_links) < 8
        ):
            _link(data_links, tag.get("href") or tag.get("src"), "", target)
        if tag.name == "link" and tag.get("type") not in {
            "application/rss+xml",
            "application/atom+xml",
        }:
            continue
        if tag.name == "link":
            label = "news feed"
        _link(links, tag.get("href") or tag.get("src"), label, target)
    title = clean(soup.title.get_text(" ", strip=True) if soup.title else meta.get("og:title"), 220)
    for tag in soup.find_all(
        ["script", "style", "template", "noscript", "nav", "footer", "header"]
    ):
        tag.decompose()
    main = soup.find("main") or soup.find("article") or soup.body or soup
    logos = _logos(main)
    text = "\n".join(dict.fromkeys(part for part in _blocks(main) if part)).strip()
    text = text or clean(main.get_text(" ", strip=True))
    if posting is not None:
        description = posting.get("description")
        if isinstance(description, str):
            text = _job_text(description) or text
        title = clean(posting.get("title"), 220) or title
        if acquisition == "page":
            acquisition = "jobposting_jsonld"
    summary = next((meta[k] for k in ("description", "og:description") if meta.get(k)), "")
    if summary or meta.get("og:site_name"):
        records.append(
            {
                "@type": "PageMetadata",
                "description": summary,
                "site_name": meta.get("og:site_name"),
            }
        )
    return Document(
        target,
        title,
        kind,
        text[:18000],
        published,
        records=records,
        links=[
            [k, v]
            for k, v in links.items()
            if topic(k, v)
            or (same_site(k, target) and crawl.page_type(k, v) != "other")
            or board(k)
            or k == root(k)
            or host(k) in {"linkedin.com", "facebook.com", "x.com", "twitter.com"}
        ][:_LINK_LIMIT],
        expires=expires,
        content_sha256=digest,
        embedded_jobs=embedded_jobs,
        acquisition=acquisition,
        data_links=[link for link in data_links if same_site(link, target)],
        script_shell=has_script and len(text) < 160 and not embedded_jobs and posting is None,
        web_technologies=markers,
        posting_data_url=posting_data_url,
        logos=logos,
        **(job_metadata(posting, target, apply_link) if posting is not None else {}),
    ).screened()


_BLOCK_TAGS = ("p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "dt", "dd", "blockquote")
_CONTAINERS = (*_BLOCK_TAGS, "div", "section", "article", "ul", "ol", "table", "figure")
_CONTROL = re.compile(r"\b(?:button|btn|cookie|consent|breadcrumb|menu)\b", re.I)


def _blocks(main) -> list[str]:
    """Visible text in reading order, one entry per block.

    Page builders set headings in ``h4``-``h6`` and lists in ``span`` and
    ``div`` elements, so reading only paragraphs, list items and the top
    three heading levels lost a services page's whole offering. A ``div``
    or ``span`` counts when it holds text and no block of its own.
    """

    parts: list[str] = []
    taken: set[int] = set()
    for tag in main.find_all(True, limit=6000):
        if len(parts) >= 400:
            break
        if tag.name in _BLOCK_TAGS:
            if tag.find(["p", "li", "tr"]) is not None:
                continue
        elif tag.name in {"div", "span"}:
            if tag.find(_CONTAINERS) is not None or _CONTROL.search(" ".join(tag.get("class", []))):
                continue
            if any(parent.name in {"a", "button", "label"} for parent in tag.parents):
                continue
        else:
            continue
        if any(id(parent) in taken for parent in tag.parents):
            continue
        taken.add(id(tag))
        parts.append(clean(tag.get_text(" ", strip=True), 1300))
    return parts


_IMAGE_FILE = re.compile(r"\.(?:png|svg|jpe?g|webp|gif|avif)$", re.I)
_LOGO_STYLE = frozenset(
    "logo logos logotype wordmark white black color colour colored coloured full dark light "
    "mono monochrome grey gray greyscale grayscale horizontal vertical stacked rgb cmyk "
    "transparent small large icon img image primary secondary reversed reverse new final "
    "web hd retina scaled copy brand badge 1x 2x 3x".split()
)


def logo_label(value: str) -> str:
    """The name a logo image shows: ``MicrosoftDynamics365_Logo_White.png``
    is "Microsoft Dynamics 365", ``Infios-Logo.png`` is "Infios"."""

    stem = value.strip()
    bare = stem.split("?", 1)[0].split("#", 1)[0]
    if "/" in bare or _IMAGE_FILE.search(bare):
        stem = _IMAGE_FILE.sub("", unquote(bare.rsplit("/", 1)[-1]))
        stem = re.sub(r"[-_]?\d+x\d+(?=$|[-_])", "", stem)
        stem = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[a-z])(?=\d)|(?<=\d)(?=[A-Z][a-z])", " ", stem)
    tokens = [token for token in re.split(r"[\s_+()|\-]+", stem) if token]
    lowered = [token.casefold().rstrip(".") for token in tokens]
    for marker in ("logo", "logos", "logotype"):
        if marker in lowered:
            index = lowered.index(marker)
            tokens = tokens[:index] or tokens[index + 1 :]
            break
    tokens = [
        token.rstrip(".")
        for token in tokens
        if token.casefold().rstrip(".") not in _LOGO_STYLE
        and not re.fullmatch(r"\d+x\d+|[0-9a-f]{10,}", token, re.I)
    ]
    if tokens and re.fullmatch(r"\d|scaled|e\d+", tokens[-1], re.I):
        tokens.pop()
    return " ".join(tokens)[:80]


def _logo_wall(image) -> bool:
    """Three or more pictures with next to no text around them."""

    for level, parent in enumerate(image.parents):
        if level >= 8 or parent.name in {"body", "main", "html", "[document]"}:
            return False
        if len(parent.find_all("img", limit=3)) >= 3:
            return len(parent.get_text(" ", strip=True)) <= 160
    return False


def _logos(main) -> list[str]:
    found: list[str] = []
    for image in main.find_all("img", limit=200):
        source = next(
            (
                image[key]
                for key in ("src", "data-src", "data-lazy-src")
                if isinstance(image.get(key), str) and not image[key].startswith("data:")
            ),
            "",
        )
        values = [image.get("alt"), image.get("title"), source]
        values = [value for value in values if isinstance(value, str) and value.strip()]
        if "logo" not in " ".join(values).casefold() and not _logo_wall(image):
            continue
        for value in values:
            label = logo_label(value)
            if len(label) >= 2 and label not in found:
                found.append(label)
        if len(found) >= 40:
            break
    return found


def _hidden(tag) -> bool:
    return (
        tag.name in {"template", "noscript"}
        or "hidden" in tag.attrs
        or "inert" in tag.attrs
        or str(tag.get("aria-hidden", "")).lower() == "true"
        or bool(
            re.search(
                r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden|"
                r"(?:opacity|font-size)\s*:\s*0(?:\s*!important)?\s*(?:;|$))",
                str(tag.get("style", "")),
                re.I,
            )
        )
    )


def _feed(target: str, body: str, kind: Kind) -> Document:
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", body, re.I):
        raise FetchError("unsupported XML declaration")
    try:
        tree = ElementTree.fromstring(body)
    except ElementTree.ParseError as exc:
        raise FetchError("malformed XML feed") from exc
    links: dict[str, str] = {}
    for item in tree.iter():
        tag = item.tag.rsplit("}", 1)[-1]
        if tag in {"url", "sitemap", "item", "entry"}:
            values = {
                child.tag.rsplit("}", 1)[-1]: child.text or child.get("href") for child in item
            }
            _link(links, values.get("loc") or values.get("link"), values.get("title") or "", target)
        if len(links) >= 8000:
            break
    relevant = [[k, v] for k, v in links.items() if topic(k, v) or "sitemap" in k]
    return Document(target, "Site feed or sitemap", kind, "", links=relevant[:_LINK_LIMIT])


def sitemap(target: str, body: str) -> dict:
    """Read sitemap inventory without applying page-text relevance filters."""
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", body, re.I):
        raise FetchError("unsupported XML declaration")
    try:
        tree = ElementTree.fromstring(body)
    except ElementTree.ParseError as exc:
        raise FetchError("malformed sitemap") from exc
    kind = tree.tag.rsplit("}", 1)[-1]
    if kind not in {"sitemapindex", "urlset"}:
        raise FetchError("not a sitemap")
    entries: dict[str, str] = {}
    size = 0
    truncated = False
    for entry in tree:
        if entry.tag.rsplit("}", 1)[-1] != ("sitemap" if kind == "sitemapindex" else "url"):
            continue
        loc = next((child.text for child in entry if child.tag.rsplit("}", 1)[-1] == "loc"), None)
        if isinstance(loc, str) and not suspicious(loc):
            try:
                address = url(loc, target)
            except ValueError:
                continue
            if address not in entries:
                size += len(address) + 4  # Normalized ASCII URL and JSON delimiters.
                if size > 1_500_000 or len(entries) >= (48 if kind == "sitemapindex" else 4000):
                    truncated = True
                    break
                entries[address] = ""
    return {"kind": kind, "urls": list(entries), "truncated": truncated}


def sitemap_directives(robots: str, origin: str) -> list[str]:
    addresses: dict[str, str] = {}
    for line in robots.splitlines():
        key, _, value = line.split("#", 1)[0].partition(":")
        if key.strip().casefold() == "sitemap":
            _link(addresses, value, "", origin)
        if len(addresses) >= 12:
            break
    return list(addresses)


def board(target: str) -> str | None:
    parts = urlsplit(target)
    provider = _ATS.get(parts.hostname)
    path = parts.path.strip("/").split("/")
    if not provider or not path or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", path[0]):
        return None
    if provider == "workable" and path[0] in {"j", "view", "jobs"}:
        return None
    slug = path[0]
    endpoints = {
        "greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
        "lever": f"https://api.lever.co/v0/postings/{slug}?mode=json&limit=60",
        "lever_eu": f"https://api.eu.lever.co/v0/postings/{slug}?mode=json&limit=60",
        "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
        "workable": f"https://www.workable.com/api/accounts/{slug}?details=true",
    }
    return endpoints[provider]


def board_documents(target: str, body: str, limit: int) -> list[Document]:
    provider = _ATS_API.get(urlsplit(target).hostname)
    if not provider:
        raise FetchError("job board endpoint redirected outside a supported provider")
    if provider == "workable" and not re.fullmatch(
        r"/api/accounts/[a-zA-Z0-9_-]{1,100}", urlsplit(target).path
    ):
        raise FetchError("Workable response redirected outside the public jobs endpoint")
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise FetchError("invalid job board response") from exc
    if provider == "greenhouse" and isinstance(payload, dict) and "absolute_url" in payload:
        return _board_entries(provider, [payload], limit)
    jobs = payload.get("jobs") if isinstance(payload, dict) else payload
    if not isinstance(jobs, list):
        raise FetchError("invalid job board payload")
    return _board_entries(provider, jobs, limit)


def greenhouse_job_links(target: str, body: str, limit: int) -> list[str]:
    parts = urlsplit(target)
    if parts.hostname != "boards-api.greenhouse.io" or not re.fullmatch(
        r"/v1/boards/[a-zA-Z0-9_-]+/jobs", parts.path
    ):
        raise FetchError("Greenhouse summary redirected outside the board endpoint")
    try:
        jobs = json.loads(body)["jobs"]
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise FetchError("invalid Greenhouse job summary") from exc
    if not isinstance(jobs, list):
        raise FetchError("invalid Greenhouse job summary")
    ranked = sorted(
        (
            entry
            for entry in jobs[:1000]
            if isinstance(entry, dict)
            and type(entry.get("id")) is int
            and entry.get("internal_job_id", True) is not None
        ),
        key=lambda item: (date_value(item.get("updated_at")) or "", item["id"]),
        reverse=True,
    )
    return [f"https://boards-api.greenhouse.io{parts.path}/{job['id']}" for job in ranked[:limit]]


def _board_entries(provider: str, jobs: list, limit: int) -> list[Document]:
    docs: list[Document] = []
    for item in jobs[:250]:
        if not isinstance(item, dict) or item.get("isListed") is False:
            continue
        if provider == "greenhouse" and item.get("internal_job_id", True) is None:
            continue
        title = clean(item.get("title") or item.get("text"), 220)
        public_url = (
            item.get("absolute_url")
            or item.get("hostedUrl")
            or item.get("jobUrl")
            or item.get("url")
        )
        if not title or not isinstance(public_url, str):
            continue
        try:
            public_url = url(public_url)
        except ValueError:
            continue
        body_html = (
            item.get("content") or item.get("descriptionHtml") or item.get("description") or ""
        )
        plain = item.get("descriptionPlain") or clean(
            BeautifulSoup(unescape(str(body_html)[:30000]), "html.parser").get_text(" ", strip=True)
        )
        extras = item.get("lists")
        if isinstance(extras, list):
            plain = (
                str(plain)
                + " "
                + " ".join(
                    BeautifulSoup(str(block.get("content", ""))[:10000], "html.parser").get_text(
                        " ", strip=True
                    )
                    for block in extras[:12]
                    if isinstance(block, dict)
                )
            )
        published = date_value(item.get("publishedAt") or item.get("first_published"))
        text = clean(plain)
        docs.append(
            Document(
                public_url,
                title,
                "jobs",
                text,
                published,
                active_board=True,
                expires=date_value(item.get("application_deadline")),
                content_sha256=hashlib.sha256((title + "\n" + text).encode()).hexdigest(),
                **job_metadata(item, public_url, item.get("applyUrl")),
            ).screened()
        )
    return sorted(docs, key=lambda doc: (doc.published or "", doc.url), reverse=True)[:limit]


def search(query: str, key: str, *, freshness: str | None = None) -> list[str]:
    params = {"q": query, "count": "8", "safesearch": "strict"}
    if freshness:
        params["freshness"] = freshness
    target = "https://api.search.brave.com/res/v1/web/search?" + urlencode(params)
    status, _, data = _request(
        target, time.monotonic() + 12, {"X-Subscription-Token": key, "Accept": "application/json"}
    )
    if status != 200:
        raise FetchError(f"web search HTTP {status}", retryable=status == 429 or status >= 500)
    return parse_in_sandbox("search", body=data.decode("utf-8", errors="replace"))


def search_links(body: str) -> list[str]:
    try:
        results = json.loads(body).get("web", {}).get("results", [])
        return [
            item["url"]
            for item in results
            if isinstance(item, dict)
            and isinstance(item.get("url"), str)
            and len(item["url"]) <= 2048
            and not suspicious(item["url"])
        ][:8]
    except (ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise FetchError("web search returned no usable results") from exc
