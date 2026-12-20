"""The live arm: ask each selected live source, in parallel, within a deadline.

``LiveQuery`` is what ``search/hybrid.py`` receives: the sources to ask,
whether the local arms run too, and the region's limits. ``run`` returns hits
in the text arm's shape and a report (one entry per source: outcome, result
count, milliseconds, the tool called, the span's ids), which the search payload
carries as ``live`` so a caller can see what was asked and what
answered. A source that fails or runs out of time is reported and skipped; it
never fails the search.

**Follow-up turns.** An answer's live query is paced by its depth
(:data:`PACES`): a source whose page carries an opaque next cursor, and whose
search tool takes one, is asked again with that cursor, unchanged, while its
pages add items it had not returned yet. Each source stops on its own rules:
``complete`` (no cursor, or a tool that pages nothing), ``no_new_evidence``
(two pages in a row adding nothing), ``budget`` (its turns), ``deadline`` (its
seconds) or ``failed`` (a later page failed; the earlier pages stand). Every
turn is its own audit row and metric. A plain search asks once, as before.
Within one answer a (source, query) pair is asked once: the loop searches the
same words more than once, and a repeat is served from the first answer,
reported ``cached`` and not counted as a call.
"""

from __future__ import annotations

import contextvars
import copy
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any

from pheasant.federation import audit, client, policy, telemetry
from pheasant.federation.hits import to_hits

_RATE: dict[str, deque[float]] = {}
_RATE_LOCK = threading.Lock()
#: Argument names a search tool may take for how many results to return.
LIMIT_ARGUMENTS = ("limit", "max_results", "first", "top_k", "count", "page_size", "pageSize")
#: Argument names a search tool may take for the page to continue from.
CURSOR_ARGUMENTS = (
    "cursor",
    "next_cursor",
    "nextCursor",
    "after",
    "page_token",
    "pageToken",
    "starting_after",
)
#: Fields an answer may carry its next page's cursor under.
CURSOR_FIELDS = ("nextCursor", "next_cursor", "next_page_token", "nextPageToken", "next")
#: Turns and seconds one source gets per search, by the answer's depth. A plain
#: search is ``search`` (one turn: unchanged); ``long`` covers deep research.
PACES: dict[str, tuple[int, float]] = {
    "search": (1, 0.0),
    "short": (2, 5.0),
    "medium": (6, 20.0),
    "long": (16, 120.0),
}
#: Pages in a row that add nothing new before a source is stopped.
STALE_TURNS = 2


def _admit(source: str, per_minute: int) -> bool:
    """A per-process sliding window: at most ``per_minute`` calls to one source."""

    if per_minute <= 0:
        return True
    now = time.monotonic()
    with _RATE_LOCK:
        window = _RATE.setdefault(source, deque())
        while window and now - window[0] > 60.0:
            window.popleft()
        if len(window) >= per_minute:
            return False
        window.append(now)
        return True


def reset_rate_limits() -> None:
    with _RATE_LOCK:
        _RATE.clear()


def search_tool(source: Any, timeout: float) -> dict[str, Any] | None:
    """The read tool a live MCP source is searched with, or ``None``."""

    settings = client.settings_of(source)
    tools = client.list_tools(source, timeout)
    usable = [
        tool
        for tool in tools
        if policy.allowed(tool["name"], tool.get("annotations"), settings.tools)
    ]
    name = policy.pick(usable, policy.SEARCH_WORDS, settings.search_tool)
    return next((tool for tool in usable if tool["name"] == name), None)


def fetch_tool(source: Any, timeout: float) -> dict[str, Any] | None:
    settings = client.settings_of(source)
    tools = client.list_tools(source, timeout)
    usable = [
        tool
        for tool in tools
        if policy.allowed(tool["name"], tool.get("annotations"), settings.tools)
    ]
    name = policy.pick(usable, policy.FETCH_WORDS, settings.fetch_tool)
    return next((tool for tool in usable if tool["name"] == name), None)


def search_arguments(tool: dict[str, Any], query: str, limit: int, fixed: dict) -> dict:
    """The arguments one search call sends: the query, a limit if it takes one,
    and the source's fixed arguments (a team, a project)."""

    properties = (tool.get("input_schema") or {}).get("properties") or {}
    arguments = dict(fixed or {})
    arguments[policy.query_argument(tool)] = query
    for name in LIMIT_ARGUMENTS:
        if name in properties and name not in arguments:
            arguments[name] = limit
            break
    return arguments


def cursor_argument(tool: dict[str, Any] | None) -> str | None:
    """The argument ``tool`` takes a page cursor under, or ``None``."""

    properties = ((tool or {}).get("input_schema") or {}).get("properties") or {}
    return next((name for name in CURSOR_ARGUMENTS if name in properties), None)


def next_cursor(result: Any) -> str | None:
    """The opaque cursor of the page after ``result``, if it says there is one."""

    if not isinstance(result, dict):
        return None
    for name in CURSOR_FIELDS:
        value = result.get(name)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            return str(value)
    info = result.get("pageInfo") or result.get("page_info")
    if isinstance(info, dict) and (info.get("hasNextPage") or info.get("has_next_page")):
        value = info.get("endCursor") or info.get("end_cursor")
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value)
    nested = result.get("data")
    return next_cursor(nested) if isinstance(nested, dict) else None


def _item_key(hit: dict[str, Any]) -> str:
    return str(hit.get("item_id") or hit.get("node_id") or "")


def _cache_key(source: str, query: str, limit: int) -> tuple[str, str, str, int]:
    from pheasant.federation import acl as live_acl

    return live_acl.caller_cache_scope(), source, " ".join(str(query).lower().split()), int(limit)


#: A source's own failures, which count toward its breaker (a refusal by
#: policy or a rate limit is not the source failing).
TRANSIENT_OUTCOMES = frozenset({"timeout", "unreachable", "error"})


@dataclass
class LiveQuery:
    """One search's live sources and limits (built by ``services/live_sources.plan``)."""

    sources: list[Any]
    settings: Any
    state: Any
    config: Any
    local: bool = True
    #: Every call this query made, over every search of an answer (an answer's
    #: loop searches many times, some at once, so each search's own report is
    #: returned by `run` and this only accumulates, under a lock).
    calls: list[dict[str, Any]] = field(default_factory=list)
    #: Turns and seconds each source gets per search (:meth:`pace`).
    max_turns: int = 1
    turn_seconds: float = 0.0
    _lock: Any = field(default_factory=threading.Lock, repr=False)
    _cache: dict[tuple[str, str, str, int], tuple[list[dict], dict]] = field(
        default_factory=dict, repr=False
    )

    def pace(self, depth: str | None) -> LiveQuery:
        """Give each source the turns and seconds an answer of ``depth`` allows."""

        self.max_turns, self.turn_seconds = PACES.get(str(depth or ""), PACES["search"])
        return self

    def apply_profile(self, profile: str | None) -> LiveQuery:
        """Apply fast-profile hard live deadline (900 ms) when requested."""
        if str(profile or "").lower() == "fast":
            from pheasant.federation.acl import FAST_LIVE_SECONDS

            self.turn_seconds = FAST_LIVE_SECONDS
            self.max_turns = 1
        return self

    @property
    def names(self) -> list[str]:
        return [source.name for source in self.sources]

    def run(self, query: str, max_results: int) -> tuple[list[dict[str, Any]], list[dict]]:
        """Every selected source's hits, interleaved by rank (the fusion reads
        ranks), and what each source was asked and answered."""

        from pheasant.telemetry.spans import span

        if not self.sources or not str(query or "").strip():
            return [], []
        timeout = float(self.settings.timeout_seconds)
        with span(
            "pheasant.live.search",
            attributes={"pheasant.live.sources": ",".join(self.names)},
        ):
            results: dict[str, tuple[list[dict], dict]] = {}
            asking = []
            for source in self.sources:
                cached = self._cached(source, query, max_results)
                if cached is not None:
                    results[source.name] = cached
                else:
                    asking.append(source)
            pool = ThreadPoolExecutor(
                max_workers=max(1, min(8, len(asking))), thread_name_prefix="pheasant-live"
            )
            futures = {
                pool.submit(
                    contextvars.copy_context().run, self._one, source, query, max_results
                ): source
                for source in asking
            }
            deadline = max(self._longest(timeout), float(self.turn_seconds or 0.0)) + 0.5
            if self.turn_seconds and self.turn_seconds <= 0.9:
                deadline = float(self.turn_seconds)
            done, pending = wait(futures, timeout=deadline) if futures else (set(), set())
            pool.shutdown(wait=False, cancel_futures=True)
            for future in done:
                source = futures[future]
                try:
                    results[source.name] = future.result()
                except Exception as exc:  # _one reports its own failures; this is a bug
                    results[source.name] = (
                        [],
                        {
                            "name": source.name,
                            "outcome": "error",
                            "results": 0,
                            "error": str(exc)[:300],
                        },
                    )
            for future in pending:
                source = futures[future]
                results[source.name] = (
                    [],
                    {"name": source.name, "outcome": "timeout", "results": 0},
                )
                telemetry.record(source.name, "timeout", self._longest(timeout))
            for source in asking:
                hits, entry = results[source.name]
                if entry.get("outcome") in ("ok", "empty"):
                    key = _cache_key(source.name, query, self._limit(source, max_results))
                    with self._lock:
                        self._cache[key] = (copy.deepcopy(hits), dict(entry))
        report = [results[name][1] for name in self.names]
        with self._lock:
            self.calls.extend(report)
        ordered = [results[name][0] for name in self.names]
        merged: list[dict[str, Any]] = []
        for rank in range(max((len(hits) for hits in ordered), default=0)):
            merged.extend(hits[rank] for hits in ordered if rank < len(hits))
        return merged, report

    def summary(self) -> dict[str, Any]:
        """Over every search so far: the sources asked, the calls each made, and
        their outcomes, with each call's trace and audit ids."""

        with self._lock:
            calls = list(self.calls)
        per: dict[str, dict[str, Any]] = {}
        for call in calls:
            entry = per.setdefault(
                call["name"], {"name": call["name"], "calls": 0, "results": 0, "outcomes": {}}
            )
            if call.get("cached"):
                entry["cached"] = entry.get("cached", 0) + 1
                continue
            entry["calls"] += 1
            if call.get("turns"):
                entry["turns"] = entry.get("turns", 0) + int(call["turns"])
            entry["results"] += int(call.get("results") or 0)
            outcome = str(call.get("outcome"))
            entry["outcomes"][outcome] = entry["outcomes"].get(outcome, 0) + 1
        return {
            "sources": [per.get(name) or {"name": name, "calls": 0} for name in self.names],
            "local": self.local,
            "calls": calls,
        }

    def _limit(self, source: Any, max_results: int) -> int:
        settings = client.settings_of(source)
        return max(1, min(int(settings.max_results or self.settings.max_results), max_results))

    def _cached(self, source: Any, query: str, max_results: int) -> tuple[list[dict], dict] | None:
        """This answer's earlier hits for the same source and words, or ``None``."""

        key = _cache_key(source.name, query, self._limit(source, max_results))
        with self._lock:
            held = self._cache.get(key)
        if held is None:
            return None
        hits, entry = held
        return copy.deepcopy(hits), {**entry, "cached": True, "duration_ms": 0.0}

    def _longest(self, timeout: float) -> float:
        return max(
            [float(client.settings_of(s).timeout_seconds or timeout) for s in self.sources]
            or [timeout]
        )

    def _ask(
        self,
        source: Any,
        query: str,
        limit: int,
        timeout: float,
        started: float,
        cursor: str | None = None,
        pages: dict[str, Any] | None = None,
    ) -> tuple[str, Any]:
        """One search call, through the source's breaker and cap
        (:mod:`pheasant.outbound`): a source that keeps failing is skipped for a
        cool-off instead of holding every answer that names it to its timeout,
        and secrets never leave in a query (:mod:`pheasant.security.egress`)."""

        from pheasant import outbound
        from pheasant.security import egress

        decision = egress.check(query, destination=f"live:{source.name}", public=False)
        if decision.held:  # a secret or identifier was cut; otherwise sent as asked
            if not decision.allowed:
                raise client.LiveCallFailed("nothing left to send", outcome="held")
            query = decision.query
        settings = client.settings_of(source)
        adapter = client.adapter_of(source)

        def ask(seconds: float) -> tuple[str, Any]:
            if adapter == "api_search":
                return "GET", client.api_search(source, query, seconds)
            if adapter == "pheasant_region":
                from pheasant.federation import regions

                headers = client.headers_of(source)
                auth = headers.get("Authorization") or headers.get("authorization") or ""
                token = auth.removeprefix("Bearer ").strip() if auth else ""
                result = regions.search_peer(
                    client.endpoint_of(source),
                    query,
                    token=token,
                    region_id=source.name,
                    max_results=limit,
                    timeout_seconds=seconds,
                )
                return "pheasant_region.search", result.get("results") or []
            tool = search_tool(source, seconds)
            if tool is None:
                raise client.LiveCallFailed(
                    "this server offers no read tool that searches", outcome="no_search_tool"
                )
            remaining = min(seconds, timeout - (time.monotonic() - started))
            if remaining <= 0:
                raise client.LiveCallFailed(f"no answer within {timeout:g}s", outcome="timeout")
            arguments = search_arguments(tool, query, limit, settings.arguments)
            paging = cursor_argument(tool)
            if pages is not None:
                pages["argument"] = paging
            if cursor is not None and paging:
                arguments[paging] = cursor  # opaque: sent back exactly as it came
            return tool["name"], client.call_tool(source, tool["name"], arguments, remaining)

        try:
            return outbound.call(
                f"live:{source.name}",
                ask,
                timeout=timeout,
                retries=0,
                transient=lambda e: getattr(e, "outcome", None) in TRANSIENT_OUTCOMES,
            )
        except outbound.OutboundRefused as refused:
            raise client.LiveCallFailed(
                f"not called ({refused.reason})", outcome=refused.reason
            ) from refused

    def _one(self, source: Any, query: str, max_results: int) -> tuple[list[dict], dict]:
        """One source's hits over its turns, and what it was asked and answered."""

        from pheasant.telemetry.spans import span

        settings = client.settings_of(source)
        timeout = float(settings.timeout_seconds or self.settings.timeout_seconds)
        limit = self._limit(source, max_results)
        adapter = client.adapter_of(source)
        turns_allowed = max(1, int(self.max_turns or 1))
        budget = max(timeout, float(self.turn_seconds or 0.0))
        started = time.monotonic()
        tool_name: str | None = None
        hits: list[dict] = []
        seen: set[str] = set()
        error: str | None = None
        outcome = "error"
        stopped: str | None = None
        turns = 0
        stale = 0
        cursor: str | None = None
        call_ids: list[str] = []
        attributes = {"pheasant.live.source": source.name, "pheasant.live.adapter": adapter}
        with span("pheasant.live.call", kind="CLIENT", attributes=attributes) as active:
            trace_id, span_id = telemetry.ids()
            while True:
                turns += 1
                turn_started = time.monotonic()
                turn_timeout = min(timeout, budget - (turn_started - started))
                pages: dict[str, Any] = {}
                turn_error: str | None = None
                found = 0
                try:
                    if not _admit(source.name, int(self.settings.calls_per_minute)):
                        raise client.LiveCallFailed(
                            f"more than {self.settings.calls_per_minute} calls a minute",
                            outcome="rate_limited",
                        )
                    tool_name, result = self._ask(
                        source, query, limit, turn_timeout, turn_started, cursor, pages
                    )
                    page = to_hits(
                        source.name,
                        result,
                        limit,
                        items_field=getattr(source.connector, "api_items_field", None),
                        content_field=getattr(source.connector, "api_content_field", None),
                    )
                    from pheasant.federation import acl as live_acl

                    page = live_acl.filter_live_hits(
                        page, acl_check=bool(getattr(settings, "acl_check", True))
                    )
                    fresh = [hit for hit in page if _item_key(hit) not in seen]
                    seen.update(_item_key(hit) for hit in fresh)
                    hits.extend(fresh)
                    found = len(fresh)
                    turn_outcome = "ok" if page else "empty"
                    cursor = next_cursor(result) if pages.get("argument") else None
                except client.LiveCallFailed as exc:
                    turn_outcome, turn_error = exc.outcome, str(exc)
                except Exception as exc:  # a malformed answer is the source's failure
                    turn_outcome = "error"
                    turn_error = str(exc).splitlines()[0][:300] if str(exc) else "error"
                turn_seconds = time.monotonic() - turn_started
                telemetry.record(source.name, turn_outcome, turn_seconds)
                call_ids.append(
                    audit.record(
                        self.state,
                        self.config,
                        source=source.name,
                        action="search" if turns == 1 else "page",
                        tool=tool_name,
                        outcome=turn_outcome,
                        results=found,
                        duration_ms=turn_seconds * 1000,
                        error=turn_error,
                        query=query,
                        trace_id=trace_id,
                        span_id=span_id,
                    )
                )
                if turns == 1:
                    outcome, error = turn_outcome, turn_error
                if turn_error is not None:
                    stopped = "failed" if turns > 1 else None
                    break
                stale = 0 if found else stale + 1
                if turns_allowed == 1:
                    break
                if cursor is None:
                    stopped = "complete"
                elif stale >= STALE_TURNS:
                    stopped = "no_new_evidence"
                elif turns >= turns_allowed:
                    stopped = "budget"
                elif budget - (time.monotonic() - started) <= 0.05:
                    stopped = "deadline"
                if stopped:
                    break
            if hits and outcome == "empty":
                outcome = "ok"
            for rank, hit in enumerate(hits):
                hit["rank"] = rank
                hit["score"] = 1.0 / (1 + rank)
            seconds = time.monotonic() - started
            if active is not None:
                active.set_attribute("pheasant.live.tool", tool_name or "")
                active.set_attribute("pheasant.live.outcome", outcome)
                active.set_attribute("pheasant.live.results", len(hits))
                active.set_attribute("pheasant.live.turns", turns)
        entry: dict[str, Any] = {
            "name": source.name,
            "key": f"@{settings.key or source.name}",
            "outcome": outcome,
            "results": len(hits),
            "duration_ms": round(seconds * 1000, 1),
            "tool": tool_name,
            "call_id": call_ids[0],
        }
        if turns_allowed > 1:
            entry["turns"] = turns
            entry["stopped"] = stopped or "failed"
            entry["call_ids"] = call_ids
            if stopped in ("budget", "deadline") and cursor is not None:
                entry["more"] = True
        if trace_id:
            entry["trace_id"] = trace_id
        if error:
            entry["error"] = error
        return hits, entry
