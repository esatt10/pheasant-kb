"""Web search for GTM research, through the region's own web research path.

GTM research has always been search-driven where it can be: a company named
without a website is found by searching its name, and a run queues searches for
news, careers pages, SEC filings, regulators and, on a deep run, the fields its
own pages left empty. It uses the search service the region's web research already uses
(``pheasant.web.search``: a SearXNG instance at ``assistant.web.search_url`` or
``PHEASANT_WEB_SEARCH_URL``), with the settings in force for the knowledge base
the research belongs to (``services.web_research.current``). Three rules:

* **The knowledge base's web research setting decides.** When its mode is
  ``off`` GTM sends no query anywhere, and the run says why. Any other mode is
  the operator's consent to send queries to the configured search service.
* **What leaves the region is the query.** GTM's queries are a company name,
  a ``site:`` restriction and field terms: public research targets, never
  anything read from the knowledge base.
* **A result is a lead, not evidence.** GTM reads each result page like any
  other public page and keeps it only when it is attributed to the company
  (``workflow``'s screening), so only pages that helped become sources.

Every search is counted on the run (``run["web_search"]``, shown in a run's
status and report under ``acquisition``) and in
``pheasant_gtm_web_searches_total{provider,outcome}``, and each step span
carries ``pheasant.gtm.added.web_searches``.

There is no other search path: with no search service connected, or with web
research off, every search step says why it is inactive. (A Brave key used to be
a fallback; it was removed so that every search GTM makes is the one the
region's web research governs and counts.)
"""

from __future__ import annotations

import inspect
import logging
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any

logger = logging.getLogger(__name__)

#: Results a search hands the workflow, at most (it reads the first six).
RESULTS = 8
NOT_CONNECTED = (
    "web search is not connected: set PHEASANT_WEB_SEARCH_URL (or assistant.web.search_url) "
    "to the region's SearXNG instance"
)
TURNED_OFF = "web research is off for this knowledge base"


@dataclass(frozen=True)
class Unavailable:
    """No search for this run, and why (falsy, so ``if searcher`` reads as before)."""

    reason: str = NOT_CONNECTED

    def __bool__(self) -> bool:
        return False


@dataclass
class RegionSearch:
    """The region's web search provider, as GTM asks it."""

    provider: Any
    knowledge_base: str | None = None
    results: int = RESULTS
    name: str = field(init=False)

    def __post_init__(self) -> None:
        self.name = str(getattr(self.provider, "name", "search") or "search")

    def search(
        self, query: str, *, since: date | None = None, until: date | None = None
    ) -> list[str]:
        from pheasant.web.search import SearchUnavailable
        from pheasant_gtm.guard import suspicious
        from pheasant_gtm.sources import FetchError

        sent_query = self.prepare_query(query)
        if sent_query is None:
            raise FetchError("web search query refused by public egress screening")
        kwargs = {}
        window = time_range(since, until)
        if window is not None:
            kwargs["time_range"] = window
        try:
            # A provider that does not implement SearXNG's optional date
            # parameter is called once without it. Do not catch TypeError from
            # inside a provider and accidentally repeat its outbound request.
            if kwargs and not _accepts_time_range(self.provider.search):
                kwargs.clear()
            hits = self.provider.search(sent_query, self.results, **kwargs)
        except SearchUnavailable as exc:
            _count(self.name, "unavailable")
            raise FetchError(str(exc), retryable=True) from exc
        urls = [hit.url for hit in hits if not suspicious(hit.url)][: self.results]
        _count(self.name, "results" if urls else "empty")
        return urls

    def prepare_query(self, query: str) -> str | None:
        """Screen a public search query before the run records or sends it."""
        from pheasant.security import egress

        decision = egress.check(query, destination="web.search", public=True)
        if not decision.allowed:
            _count(self.name, "refused")
            return None
        return decision.query


def time_range(
    since: date | None, until: date | None, *, today: date | None = None
) -> str | None:
    """Recent SearXNG window when it covers the requested interval.

    SearXNG windows count back from now. A historical interval ending before
    today cannot be represented, so leave filtering to downstream date checks.
    """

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


def _accepts_time_range(search: Any) -> bool:
    """Whether the provider declares the optional SearXNG date argument."""

    try:
        parameters = inspect.signature(search).parameters.values()
    except (TypeError, ValueError):
        # Unknown signatures should receive the documented kwargs; a provider
        # error is surfaced once instead of being mistaken for incompatibility.
        return True
    return any(
        parameter.name == "time_range"
        or parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )


def for_knowledge_base(config: Any, state: Any, knowledge_base: str | None) -> Any:
    """The search GTM may use for ``knowledge_base``: a :class:`RegionSearch`,
    or :class:`Unavailable` with the reason."""

    if config is None or state is None:
        return Unavailable()
    try:
        from pheasant.services import ServiceContext, web_research
        from pheasant.web.search import provider_for

        context = ServiceContext(config=config, state=state, searcher=None)
        settings = web_research.current(context, knowledge_base)
        provider = provider_for(settings)
    except Exception as exc:  # noqa: BLE001 - search is an enhancement, never a failure
        logger.warning("GTM could not read the web research settings: %s", exc)
        return Unavailable()
    if provider is None:
        return Unavailable()
    if settings.mode == "off":
        return Unavailable(TURNED_OFF)
    return RegionSearch(provider, knowledge_base)


def resolve(env: dict | None, searcher: Any) -> Any:
    """What a workflow step searches with.

    ``env`` is the tests' and the CLI's explicit environment: ``searcher`` in it
    wins. Otherwise the caller's ``searcher``. Anything that cannot search (none,
    or a bare string such as an old checkpoint's Brave key) is :class:`Unavailable`.
    """

    chosen = env.get("searcher") if env is not None else searcher
    if chosen is None or isinstance(chosen, str):
        return Unavailable()
    return chosen


def provider_name(searcher: Any) -> str:
    return str(getattr(searcher, "name", "search"))


def reason(searcher: Any) -> str:
    return getattr(searcher, "reason", None) or NOT_CONNECTED


def record(run: dict, searcher: Any, query: dict, results: int | None, error: str = "") -> None:
    """Count one search on the run: what the run's status and report show."""

    held = run.setdefault(
        "web_search", {"provider": "", "searches": 0, "results": 0, "failures": 0}
    )
    held["provider"] = provider_name(searcher)
    held["searches"] += 1
    if results is None:
        held["failures"] += 1
        held["last_error"] = error[:300]
    else:
        held["results"] += results
    # What the GTM page shows as the run's latest search (`catalog_activity`).
    held["last_query"] = str(query.get("query") or "")[:200]
    held["last_at"] = time.time()
    query["provider"] = held["provider"]
    query["results"] = results or 0


def note_unavailable(run: dict, searcher: Any) -> None:
    """Say once on the run why its searches did not run."""

    held = run.setdefault(
        "web_search", {"provider": "", "searches": 0, "results": 0, "failures": 0}
    )
    held["unavailable"] = reason(searcher)


def _count(provider: str, outcome: str) -> None:
    from pheasant_gtm import telemetry

    telemetry.web_search(provider, outcome)
