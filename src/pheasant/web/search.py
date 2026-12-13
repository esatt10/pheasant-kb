"""A web search provider: the question's words in, result URLs out.

One provider today, Brave's Search API, the one the GTM extension already
reads with ``BRAVE_SEARCH_API_KEY``, so a region that has the key for GTM has
it for research too. The key is read through ``connections.resolve.secret``:
the environment variable first, then a connected ``brave_search`` account.

What leaves the region is the query and the key. The query is the question as
asked (``services.web_research`` sends nothing else from the knowledge base),
and results are parsed as data: a URL longer than 2,048 characters, one that is
not http(s), or a body that is not the documented JSON is dropped, never
followed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

from pheasant.web import Getter, default_getter

BRAVE_ENDPOINT = "https://api.search.brave.com/res/v1/web/search"


class SearchUnavailable(RuntimeError):
    """The provider could not answer (refused, unreachable, unreadable)."""


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str = ""
    snippet: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"url": self.url, "title": self.title, "snippet": self.snippet}


class BraveSearch:
    """Brave's web search API (``X-Subscription-Token``)."""

    name = "brave"

    def __init__(self, key: str, *, getter: Getter | None = None, timeout: float = 10.0) -> None:
        self._key = key
        self._get = getter or default_getter()
        self._timeout = timeout

    def search(self, query: str, count: int = 6) -> list[SearchHit]:
        params = {"q": query[:400], "count": str(max(1, min(20, count))), "safesearch": "strict"}
        url = f"{BRAVE_ENDPOINT}?{urlencode(params)}"
        headers = {"X-Subscription-Token": self._key, "Accept": "application/json"}
        try:
            status, _, body = self._get(url, headers, self._timeout)
        except (OSError, ValueError) as exc:
            raise SearchUnavailable(f"web search unreachable ({exc})") from exc
        if status != 200:
            raise SearchUnavailable(f"web search answered HTTP {status}")
        return parse_brave(body, count)


def parse_brave(body: bytes | str, count: int = 20) -> list[SearchHit]:
    """``web.results[]`` as hits; anything else is :class:`SearchUnavailable`."""

    try:
        text = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
        results = json.loads(text).get("web", {}).get("results", [])
    except (ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise SearchUnavailable("web search returned no usable results") from exc
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in results if isinstance(results, list) else []:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or len(url) > 2048 or url in seen:
            continue
        if urlsplit(url).scheme not in {"http", "https"}:
            continue
        seen.add(url)
        hits.append(
            SearchHit(
                url=url, title=_text(item.get("title")), snippet=_text(item.get("description"))
            )
        )
        if len(hits) >= count:
            break
    return hits


def _text(value: Any, limit: int = 400) -> str:
    """Plain text of a result field (Brave marks matches up with ``<strong>``)."""

    import re

    words = " ".join(re.sub(r"<[^>]+>", "", str(value or "")).split())
    return words[:limit]


def provider_for(settings: Any, *, getter: Getter | None = None) -> BraveSearch | None:
    """The configured provider, or ``None`` when no key reaches this process."""

    from pheasant.connections.resolve import secret

    key = secret(str(getattr(settings, "api_key_env", "") or "BRAVE_SEARCH_API_KEY"))
    if not key:
        return None
    timeout = float(getattr(settings, "request_timeout_seconds", 10.0) or 10.0)
    return BraveSearch(key, getter=getter, timeout=timeout)
