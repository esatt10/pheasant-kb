"""The live arm: ask each selected live source, in parallel, within a deadline.

``LiveQuery`` is what ``search/hybrid.py`` receives: the sources to ask,
whether the local arms run too, and the region's limits. ``run`` returns hits
in the text arm's shape and a report (one entry per source: outcome, result
count, milliseconds, the tool called, the span's ids), which the search payload
carries as ``live`` so a caller can see what was asked and what
answered. A source that fails or runs out of time is reported and skipped; it
never fails the search.
"""

from __future__ import annotations

import contextvars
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
    _lock: Any = field(default_factory=threading.Lock, repr=False)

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
            pool = ThreadPoolExecutor(
                max_workers=min(8, len(self.sources)), thread_name_prefix="pheasant-live"
            )
            futures = {
                pool.submit(
                    contextvars.copy_context().run, self._one, source, query, max_results
                ): source
                for source in self.sources
            }
            done, pending = wait(futures, timeout=self._longest(timeout) + 0.5)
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
            entry["calls"] += 1
            entry["results"] += int(call.get("results") or 0)
            outcome = str(call.get("outcome"))
            entry["outcomes"][outcome] = entry["outcomes"].get(outcome, 0) + 1
        return {
            "sources": [per.get(name) or {"name": name, "calls": 0} for name in self.names],
            "local": self.local,
            "calls": calls,
        }

    def _longest(self, timeout: float) -> float:
        return max(
            [float(client.settings_of(s).timeout_seconds or timeout) for s in self.sources]
            or [timeout]
        )

    def _ask(
        self, source: Any, query: str, limit: int, timeout: float, started: float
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
            tool = search_tool(source, seconds)
            if tool is None:
                raise client.LiveCallFailed(
                    "this server offers no read tool that searches", outcome="no_search_tool"
                )
            remaining = min(seconds, timeout - (time.monotonic() - started))
            if remaining <= 0:
                raise client.LiveCallFailed(f"no answer within {timeout:g}s", outcome="timeout")
            arguments = search_arguments(tool, query, limit, settings.arguments)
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
        from pheasant.telemetry.spans import span

        settings = client.settings_of(source)
        timeout = float(settings.timeout_seconds or self.settings.timeout_seconds)
        limit = max(1, min(int(settings.max_results or self.settings.max_results), max_results))
        adapter = client.adapter_of(source)
        started = time.monotonic()
        tool_name: str | None = None
        hits: list[dict] = []
        error: str | None = None
        attributes = {"pheasant.live.source": source.name, "pheasant.live.adapter": adapter}
        with span("pheasant.live.call", kind="CLIENT", attributes=attributes) as active:
            trace_id, span_id = telemetry.ids()
            try:
                if not _admit(source.name, int(self.settings.calls_per_minute)):
                    raise client.LiveCallFailed(
                        f"more than {self.settings.calls_per_minute} calls a minute",
                        outcome="rate_limited",
                    )
                tool_name, result = self._ask(source, query, limit, timeout, started)
                hits = to_hits(
                    source.name,
                    result,
                    limit,
                    items_field=getattr(source.connector, "api_items_field", None),
                    content_field=getattr(source.connector, "api_content_field", None),
                )
                outcome = "ok" if hits else "empty"
            except client.LiveCallFailed as exc:
                outcome, error = exc.outcome, str(exc)
            except Exception as exc:  # a malformed answer is the source's failure
                outcome, error = "error", str(exc).splitlines()[0][:300] if str(exc) else "error"
            seconds = time.monotonic() - started
            if active is not None:
                active.set_attribute("pheasant.live.tool", tool_name or "")
                active.set_attribute("pheasant.live.outcome", outcome)
                active.set_attribute("pheasant.live.results", len(hits))
        telemetry.record(source.name, outcome, seconds)
        call_id = audit.record(
            self.state,
            self.config,
            source=source.name,
            action="search",
            tool=tool_name,
            outcome=outcome,
            results=len(hits),
            duration_ms=seconds * 1000,
            error=error,
            query=query,
            trace_id=trace_id,
            span_id=span_id,
        )
        entry: dict[str, Any] = {
            "name": source.name,
            "key": f"@{settings.key or source.name}",
            "outcome": outcome,
            "results": len(hits),
            "duration_ms": round(seconds * 1000, 1),
            "tool": tool_name,
            "call_id": call_id,
        }
        if trace_id:
            entry["trace_id"] = trace_id
        if error:
            entry["error"] = error
        return hits, entry
