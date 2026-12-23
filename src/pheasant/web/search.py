from __future__ import annotations

import copy
import inspect
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pheasant.web import Getter

MAX_ANSWER_BYTES = 2 * 1024 * 1024


class SearchUnavailable(RuntimeError): ...


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str = ""
    snippet: str = ""
    passage: str = ""
    published: str = ""
    provider: str = ""
    cost_micros: int | None = None
    as_of: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"url": self.url, "title": self.title, "snippet": self.snippet}

    def public(self) -> dict[str, Any]:
        out: dict[str, Any] = dict(self.as_dict())
        for name in ("passage", "published", "provider", "as_of"):
            value = getattr(self, name)
            if value:
                out[name] = value
        if self.cost_micros is not None:
            out["cost_micros"] = self.cost_micros
        return out


class SearchProvider(Protocol):
    name: str

    def search(self, query: str, count: int = 6) -> list[SearchHit]: ...


TIME_RANGES = ("day", "week", "month", "year")


class SearxngSearch:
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
    found: list[SearchHit] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str):
            continue
        found.append(
            SearchHit(url=url, title=_text(item.get("title")), snippet=_text(item.get("content")))
        )
    return _dedupe(found, count)


def _dedupe(items: list[SearchHit], count: int) -> list[SearchHit]:
    hits: list[SearchHit] = []
    deferred: list[SearchHit] = []
    seen: set[tuple] = set()
    hosts: dict[str, int] = {}
    for hit in items:
        url = hit.url
        if len(url) > 2048:
            continue
        try:
            parts = urlsplit(url)
            host = parts.hostname
            if parts.scheme not in {"http", "https"} or not host or parts.username is not None:
                continue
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
        hosts[host] = hosts.get(host, 0) + 1
        if hosts[host] > 2:
            deferred.append(hit)
        else:
            hits.append(hit)
        if len(hits) >= count:
            break
    return (hits + deferred)[:count]


def _text(value: Any, limit: int = 400) -> str:
    words = " ".join(re.sub(r"<[^>]+>", "", str(value or "")).split())
    return words[:limit]


def search_endpoint(settings: Any) -> str | None:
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


FACTORIES: dict[str, Callable[[Any, Getter | None], SearchProvider | None]] = {
    "searxng": _searxng,
}


def provider_for(settings: Any, *, getter: Getter | None = None) -> SearchProvider | None:
    factory = FACTORIES.get(str(getattr(settings, "provider", "") or "searxng"))
    return factory(settings, getter) if factory is not None else None


def accepts(search: Any, name: str) -> bool:
    try:
        parameters = inspect.signature(search).parameters.values()
    except (TypeError, ValueError):
        return True
    return any(
        parameter.name == name or parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )


def accepts_time_range(search: Any) -> bool:
    return accepts(search, "time_range")


class ProviderChain:
    def __init__(self, providers: list[Any]) -> None:
        self.providers = list(providers)
        self.name = "+".join(str(getattr(p, "name", "?")) for p in self.providers)
        timeouts = [float(p._timeout) for p in self.providers if hasattr(p, "_timeout")]
        self._timeout = min(timeouts) if timeouts else 10.0
        self.last_provider = ""
        self.last_cost_micros: int | None = None
        self.as_of = next((p.as_of for p in self.providers if getattr(p, "as_of", None)), None)
        self.fallbacks: list[dict[str, str]] = []

    def search(self, query: str, count: int = 6, **kwargs: Any) -> list[SearchHit]:
        from pheasant import outbound

        self.fallbacks = []
        self.last_provider = ""
        self.last_cost_micros = None
        for provider in self.providers:
            child = copy.copy(provider)
            if hasattr(child, "_timeout"):
                child._timeout = min(float(child._timeout), float(self._timeout))
            passed = {k: v for k, v in kwargs.items() if accepts(child.search, k)}
            try:
                hits = child.search(query, count, **passed)
            except (SearchUnavailable, outbound.OutboundRefused) as exc:
                name = str(getattr(provider, "name", "?"))
                self.fallbacks.append({"provider": name, "reason": str(exc)[:300]})
                if getattr(exc, "halt", False):
                    raise
                continue
            self.last_provider = str(getattr(provider, "name", ""))
            self.last_cost_micros = getattr(child, "last_cost_micros", None)
            return hits
        raise SearchUnavailable(
            "web search unavailable: "
            + "; ".join(f"{f['provider']}: {f['reason']}" for f in self.fallbacks)
        )
