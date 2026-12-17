"""A web search provider: the question's words in, result URLs out.

Providers sit behind one small interface (:class:`SearchProvider`: a ``name``
and ``search(query, count)``) and are chosen by ``assistant.web.provider``
through :data:`FACTORIES`, so another engine is one factory more and no caller
changes.

The default, and today the only one, is **SearXNG**: a free, open-source
metasearch service that needs no account and no key, run by the operator
(``deploy/compose/docker-compose.web-search.yml`` starts one beside the stack)
and reached at ``assistant.web.search_url`` or the variable
``search_url_env`` names (``PHEASANT_WEB_SEARCH_URL``). Its JSON answer
(``/search?format=json``) must be enabled in its ``settings.yml``, which the
shipped overlay does. Microsoft retired the Bing Search APIs on 11 August 2025
and Google's Custom Search JSON API is closed to new customers, so neither is
offered; a paid engine that comes later is a factory here.

What leaves the region is the query and nothing else. The query is the
question as asked (``services.web_research`` sends nothing else from the
knowledge base), and results are parsed as data: a URL longer than 2,048
characters, one that is not http(s), or a body that is not the documented JSON
is dropped, never followed. The pages behind the results are read by
``web.reader``, public addresses only. The search endpoint itself is the
deployment's own setting, never a runtime one and never anything read, which
is why it may be an address on the region's private network.
"""

from __future__ import annotations

import inspect
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pheasant.web import Getter

#: Bytes of a search answer read, at most.
MAX_ANSWER_BYTES = 2 * 1024 * 1024


class SearchUnavailable(RuntimeError):
    """The provider could not answer (refused, unreachable, unreadable)."""


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str = ""
    snippet: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"url": self.url, "title": self.title, "snippet": self.snippet}


class SearchProvider(Protocol):
    """What web research needs of an engine."""

    name: str

    def search(self, query: str, count: int = 6) -> list[SearchHit]: ...


#: SearXNG's ``time_range`` values, narrowest first.
TIME_RANGES = ("day", "week", "month", "year")


class SearxngSearch:
    """A SearXNG instance's JSON search (``GET /search?format=json``)."""

    name = "searxng"

    def __init__(
        self,
        endpoint: str,
        *,
        getter: Getter | None = None,
        timeout: float = 10.0,
        user_agent: str = "PheasantResearch/1.0",
    ) -> None:
        self._endpoint = endpoint
        self._get = getter or endpoint_getter
        self._timeout = timeout
        self._user_agent = user_agent

    def search(
        self, query: str, count: int = 6, *, time_range: str | None = None
    ) -> list[SearchHit]:
        """``time_range`` (one of :data:`TIME_RANGES`) asks for recent results
        only; engines that cannot filter by date ignore it."""
        query = " ".join(query.split())[:400]
        if not query or count <= 0:
            return []
        params = {
            "q": query,
            "format": "json",
            "safesearch": "2",
            "categories": "general",
        }
        if time_range in TIME_RANGES:
            params["time_range"] = time_range
        url = f"{self._endpoint}?{urlencode(params)}"
        headers = {"Accept": "application/json", "User-Agent": self._user_agent}
        try:
            status, _, body = self._get(url, headers, self._timeout)
        except (OSError, ValueError) as exc:
            raise SearchUnavailable(f"web search unreachable ({exc})") from exc
        if status == 403:
            raise SearchUnavailable(
                "web search answered HTTP 403: the SearXNG instance must allow "
                "format=json (search.formats in its settings.yml)"
            )
        if status != 200:
            raise SearchUnavailable(f"web search answered HTTP {status}")
        return parse_searxng(body, count)


def parse_searxng(body: bytes | str, count: int = 20) -> list[SearchHit]:
    """``results[]`` as hits; anything else is :class:`SearchUnavailable`."""

    try:
        text = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
        payload = json.loads(text)
        results = payload.get("results")
        if not isinstance(results, list):
            raise ValueError("missing results list")
    except (ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise SearchUnavailable("web search returned no usable results") from exc
    if count <= 0:
        return []
    if not results and payload.get("unresponsive_engines"):
        raise SearchUnavailable("web search returned no hits and reported engine failures")
    hits: list[SearchHit] = []
    deferred: list[SearchHit] = []
    seen: set[tuple] = set()
    hosts: dict[str, int] = {}
    for item in results:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or len(url) > 2048:
            continue
        try:
            parts = urlsplit(url)
            host = parts.hostname
            if parts.scheme not in {"http", "https"} or not host or parts.username is not None:
                continue
            # Dedupe tracking links without rewriting the actual URL or signed parameters.
            params = tuple(
                (key, value)
                for key, value in parse_qsl(parts.query, keep_blank_values=True)
                if not key.lower().startswith("utm_") and key.lower() not in {"fbclid", "gclid"}
            )
            key = (parts.scheme, host, parts.port, parts.path or "/", params)
        except ValueError:
            continue
        if key in seen:
            continue
        seen.add(key)
        hit = SearchHit(url=url, title=_text(item.get("title")), snippet=_text(item.get("content")))
        # Preserve the leading two results from a host, then make room for
        # independent publishers. Site-specific queries can still fill the list.
        hosts[host] = hosts.get(host, 0) + 1
        if hosts[host] > 2:
            deferred.append(hit)
        else:
            hits.append(hit)
        if len(hits) >= count:
            break
    return (hits + deferred)[:count]


def _text(value: Any, limit: int = 400) -> str:
    """Plain text of a result field (engines mark matches up with tags)."""

    words = " ".join(re.sub(r"<[^>]+>", "", str(value or "")).split())
    return words[:limit]


def search_endpoint(settings: Any) -> str | None:
    """The configured instance's ``/search`` URL, or ``None`` when none is set.

    ``search_url`` in the config wins over the variable ``search_url_env``
    names. A base (``http://searxng:8080``) gets ``/search``; anything that is
    not an http(s) URL with a host is no endpoint.
    """

    raw = str(getattr(settings, "search_url", "") or "").strip()
    if not raw:
        variable = str(getattr(settings, "search_url_env", "") or "")
        raw = os.environ.get(variable, "").strip() if variable else ""
    if not raw:
        return None
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    path = parts.path.rstrip("/")
    if not path.endswith("/search"):
        path = f"{path}/search"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def endpoint_getter(url: str, headers: dict, timeout: float) -> tuple[int, dict, bytes]:
    """POST form data to keep search terms out of access-log URLs. No redirects.

    Not ``web_discovery._get``, which refuses private addresses: the endpoint
    is the operator's own service, often on the region's private network. A
    redirect is answered as its status, never followed, so the endpoint cannot
    send the query anywhere the operator did not name.
    """

    import urllib.error
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> None:
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    parts = urlsplit(url)
    request = urllib.request.Request(
        urlunsplit(parts._replace(query="", fragment="")),
        data=parts.query.encode("ascii"),
        headers={**headers, "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(MAX_ANSWER_BYTES + 1)
            if len(body) > MAX_ANSWER_BYTES:
                raise ValueError("web search answer is too large")
            return response.status, dict(response.headers), body
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {}), b""


def _searxng(settings: Any, getter: Getter | None) -> SearchProvider | None:
    endpoint = search_endpoint(settings)
    if endpoint is None:
        return None
    return SearxngSearch(
        endpoint,
        getter=getter,
        timeout=float(getattr(settings, "request_timeout_seconds", 10.0) or 10.0),
        user_agent=str(getattr(settings, "user_agent", "") or "PheasantResearch/1.0"),
    )


#: ``assistant.web.provider`` -> a factory returning the provider, or ``None``
#: when it is not connected in this process.
FACTORIES: dict[str, Callable[[Any, Getter | None], SearchProvider | None]] = {
    "searxng": _searxng,
}


def provider_for(settings: Any, *, getter: Getter | None = None) -> SearchProvider | None:
    """The configured provider, or ``None`` when it is not connected here."""

    factory = FACTORIES.get(str(getattr(settings, "provider", "") or "searxng"))
    return factory(settings, getter) if factory is not None else None


def accepts_time_range(search: Any) -> bool:
    """Whether the provider declares the optional SearXNG date argument."""

    try:
        parameters = inspect.signature(search).parameters.values()
    except (TypeError, ValueError):
        # Unknown signatures should receive the documented kwargs; a provider
        # error is surfaced once instead of being mistaken for incompatibility.
        return True
    return any(
        parameter.name == "time_range" or parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )
