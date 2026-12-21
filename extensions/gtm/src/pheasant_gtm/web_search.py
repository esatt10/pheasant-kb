from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any

logger = logging.getLogger(__name__)

RESULTS = 8
NOT_CONNECTED = (
    "web search is not connected: set PHEASANT_WEB_SEARCH_URL (or assistant.web.search_url) "
    "to the region's SearXNG instance, or connect Exa and add it to the knowledge base's "
    "web search providers"
)
CATEGORY_BY_KIND = {"identity": "company", "news": "news"}
TURNED_OFF = "web research is off for this knowledge base"


@dataclass(frozen=True)
class Unavailable:
    reason: str = NOT_CONNECTED

    def __bool__(self) -> bool:
        return False


@dataclass
class RegionSearch:
    provider: Any
    knowledge_base: str | None = None
    results: int = RESULTS
    name: str = field(init=False)
    last_provider: str = field(init=False)

    def __post_init__(self) -> None:
        self.name = str(getattr(self.provider, "name", "search") or "search")
        self.last_provider = ""

    def search(
        self,
        query: str,
        *,
        since: date | None = None,
        until: date | None = None,
        kind: str | None = None,
    ) -> list[str]:
        from pheasant.web.search import SearchUnavailable, accepts
        from pheasant_gtm.guard import suspicious
        from pheasant_gtm.sources import FetchError

        sent_query = self.prepare_query(query)
        if sent_query is None:
            raise FetchError("web search query refused by public egress screening")
        wanted: dict[str, Any] = {
            "time_range": time_range(since, until),
            "since": since,
            "until": until if since is not None else None,
            "category": CATEGORY_BY_KIND.get(kind or ""),
        }
        kwargs = {
            key: value
            for key, value in wanted.items()
            if value is not None and accepts(self.provider.search, key)
        }
        self.last_provider = ""
        try:
            hits = self.provider.search(sent_query, self.results, **kwargs)
        except SearchUnavailable as exc:
            _count(self.name, "unavailable")
            raise FetchError(str(exc), retryable=True) from exc
        self.last_provider = str(getattr(self.provider, "last_provider", "") or self.name)
        urls = [hit.url for hit in hits if not suspicious(hit.url)][: self.results]
        _count(self.last_provider, "results" if urls else "empty")
        return urls

    def prepare_query(self, query: str) -> str | None:
        from pheasant.security import egress

        decision = egress.check(query, destination="web.search", public=True)
        if not decision.allowed:
            _count(self.name, "refused")
            return None
        return decision.query


def time_range(since: date | None, until: date | None, *, today: date | None = None) -> str | None:
    if since is None:
        return None
    today = today or date.today()
    end = until or today
    if end < today or since > today:
        return None
    days = (today - since).days
    for limit, name in ((1, "day"), (7, "week"), (31, "month"), (366, "year")):
        if days <= limit:
            return name
    return None


def for_knowledge_base(config: Any, state: Any, knowledge_base: str | None) -> Any:
    if config is None or state is None:
        return Unavailable()
    try:
        from pheasant.services import ServiceContext, search_providers, web_research

        context = ServiceContext(config=config, state=state, searcher=None)
        settings = web_research.current(context, knowledge_base)
        provider = search_providers.provider_chain(context, knowledge_base, "gtm", caller="gtm")
    except Exception as exc:  # noqa: BLE001 - search is an enhancement, never a failure
        logger.warning("GTM could not read the web research settings: %s", exc)
        return Unavailable()
    if provider is None:
        return Unavailable()
    if settings.mode == "off":
        return Unavailable(TURNED_OFF)
    return RegionSearch(provider, knowledge_base)


def resolve(env: dict | None, searcher: Any) -> Any:
    chosen = env.get("searcher") if env is not None else searcher
    if chosen is None or isinstance(chosen, str):
        return Unavailable()
    return chosen


def provider_name(searcher: Any) -> str:
    return str(getattr(searcher, "name", "search"))


def reason(searcher: Any) -> str:
    return getattr(searcher, "reason", None) or NOT_CONNECTED


def record(run: dict, searcher: Any, query: dict, results: int | None, error: str = "") -> None:
    held = run.setdefault(
        "web_search", {"provider": "", "searches": 0, "results": 0, "failures": 0}
    )
    held["provider"] = getattr(searcher, "last_provider", None) or provider_name(searcher)
    held["searches"] += 1
    if results is None:
        held["failures"] += 1
        held["last_error"] = error[:300]
    else:
        held["results"] += results
    held["last_query"] = str(query.get("query") or "")[:200]
    held["last_at"] = time.time()
    query["provider"] = held["provider"]
    query["results"] = results or 0


def note_unavailable(run: dict, searcher: Any) -> None:
    held = run.setdefault(
        "web_search", {"provider": "", "searches": 0, "results": 0, "failures": 0}
    )
    held["unavailable"] = reason(searcher)


def _count(provider: str, outcome: str) -> None:
    from pheasant_gtm import telemetry

    telemetry.web_search(provider, outcome)
