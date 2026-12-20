"""What each HTTP route is, for the interaction ledger.

The ledger used to record an HTTP call by its first path segment and nothing
else unless the handler happened to call ``record_retrieval``: three routes
of about two hundred. ``POST /sources/x/disable`` and ``GET /sources`` were
the same ``/sources`` row, a source registered by a script and the web app's
once-a-second poll of the source list were indistinguishable, and opening
the Usage page wrote rows into the ledger it was reading.

So every route is classified here, declaratively, by its template:

* ``question`` / ``search`` -- what the usage totals count. Declared here,
  then *measured* (``row_settle.settle``): a row counts as a question only
  when the meter counted an answer inside its call;
* ``action`` -- a write, with a compact, non-secret summary of what it did
  (ids, names, counts, which settings changed -- never a value of a key that
  looks like a credential, and never a URL, only how many);
* ``read`` -- a read a person asked for;
* ``poll`` -- a read a page repeats on a timer (sampled, ``polls``);
* ``admin_read`` -- reading the ledger or the access list: always recorded,
  as an audit trail, and kept out of the question, action and job views;
* ``internal`` -- one tier calling another (``internal_hops``).

The table is by family, not by catch-all: a route whose template no entry
names is ``unmapped``, and ``tests/test_traceability.py`` fails listing
it, so a new surface cannot go dark. First match wins.
"""

from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any

from pheasant.telemetry.call_summary import (
    MAX_VALUE,
    changed_keys,
    joined_queries,
    summary,
)
from pheasant.telemetry.metrics import REGISTRY

Extractor = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]

READS = frozenset({"GET"})
WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
ANY = READS | WRITES

#: Largest JSON body the middleware keeps for the extractor and the session.
MAX_BODY_BYTES = 64 * 1024


def source_created(path_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    urls = body.get("urls")
    out = {
        "source_name": str(body.get("name") or "")[:MAX_VALUE] or None,
        "type": body.get("type"),
        "url_count": len(urls) if isinstance(urls, list) else (1 if body.get("target") else 0),
        "sync_now": body.get("sync_now"),
    }
    return {key: value for key, value in out.items() if value is not None}


def key_change(path_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    return {}  # the op is the method; never the key


@dataclass(frozen=True)
class Rule:
    methods: frozenset[str]
    pattern: str
    kind: str
    extract: Extractor | None = None


def _r(methods: frozenset[str], pattern: str, kind: str, extract: Extractor | None = None) -> Rule:
    return Rule(methods, pattern, kind, extract)


#: Settings and configuration writes: their keys, never their values.
_SETTINGS = (
    "/config",
    "/config/section/*",
    "/knowledge-base",
    "/assistant/retrieval",
    "/artifacts/settings",
    "/models/defaults",
    "/models/embedding",
    "/models/prices",
    "/models/routing",
    "/region/controls",
    "/research/settings",
    "/assistant/reuse/settings",
    "/search/embeddings",
    "/sync/pipelines/defaults",
    "/sync/pipelines/*",
    "/tuning/pinned",
    "/live-sources/settings",
    "/workplace/settings",
    "/guard/policy",
)

RULES: tuple[Rule, ...] = (
    # The tiers' own hops, whatever the method.
    _r(ANY, "/internal/*", "internal"),
    # What the usage totals count.
    _r(WRITES, "/assistant/chat", "question"),
    _r(WRITES, "/assistant/chat/stream", "question"),
    _r(WRITES, "/assistant/assess", "question"),
    _r(WRITES, "/assistant/visual", "question"),
    _r(WRITES, "/search", "search"),
    _r(WRITES, "/search/batch", "search"),
    _r(WRITES, "/relevant-files", "search"),
    # Reading the ledger and who may use the region: an audit trail.
    _r(READS, "/usage*", "admin_read"),
    _r(READS, "/access*", "admin_read"),
    _r(READS, "/audit*", "admin_read"),
    # What a page repeats on a timer.
    _r(READS, "/jobs", "poll"),
    _r(READS, "/jobs/*", "poll"),
    _r(READS, "/queue", "poll"),
    _r(READS, "/indexing/timings", "poll"),
    _r(READS, "/activity", "poll"),
    _r(READS, "/activity/*", "poll"),
    _r(READS, "/overview", "poll"),
    _r(READS, "/knowledge-base/overview", "poll"),
    _r(READS, "/region/status", "poll"),
    _r(READS, "/sync/status", "poll"),
    _r(READS, "/ingest/status", "poll"),
    _r(READS, "/ingest/monitor", "poll"),
    _r(READS, "/evaluation/status", "poll"),
    _r(READS, "/tuning/status", "poll"),
    _r(READS, "/assistant/status", "poll"),
    _r(READS, "/sources/*/wait", "poll"),
    _r(READS, "/visibility/wait", "poll"),
    # Writes with a specific summary.
    _r(frozenset({"POST"}), "/sources", "action", source_created),
    _r(frozenset({"POST"}), "/sources/quick-add", "action", source_created),
    _r(frozenset({"POST", "DELETE"}), "/assistant/key", "action", key_change),
    *(_r(frozenset({"PUT", "PATCH"}), pattern, "action", changed_keys) for pattern in _SETTINGS),
    # Every family a person or script reads and writes.
    *(
        rule
        for family in (
            "/access",
            "/activity",
            "/artifacts",
            "/assistant",
            "/auth",
            "/config",
            "/conflicts",
            "/connections",
            "/documents",
            "/entities",
            "/evaluation",
            "/evidence",
            "/extensions",
            "/federation",
            "/files",
            "/fleet",
            "/fs",
            "/gaps",
            "/graph",
            "/guard",
            "/ingest",
            "/interactions",
            "/jobs",
            "/knowledge-base",
            "/knowledge-bases",
            "/live-sources",
            "/media",
            "/models",
            "/nodes",
            "/quality",
            "/readiness",
            "/region",
            "/search",
            "/research",
            "/security",
            "/settings",
            "/snapshots",
            "/sources",
            "/stewardship",
            "/sync",
            "/tables",
            "/taxonomy",
            "/telemetry",
            "/tuning",
            "/verifications",
            "/watches",
            "/webhooks",
            # Extensions register their own families.
            "/gtm",
            "/workplace",
        )
        for rule in (
            _r(READS, family, "read"),
            _r(READS, family + "/*", "read"),
            _r(WRITES, family, "action", summary),
            _r(WRITES, family + "/*", "action", summary),
        )
    ),
    # The API's own description, and the MCP mount's info page.
    _r(READS, "/docs*", "read"),
    _r(READS, "/openapi.json", "read"),
    _r(READS, "/redoc", "read"),
    _r(READS, "/mcp/info", "read"),
    _r(ANY, "/mcp", "read"),
    # Probes and the scrape: never observed (`UNOBSERVED_PATHS`), mapped so
    # the table is complete.
    _r(READS, "/health", "poll"),
    _r(READS, "/ready", "poll"),
    _r(READS, "/metrics", "poll"),
)


def rule_for(method: str, template: str | None) -> Rule | None:
    """The first rule naming ``method`` and ``template``; ``None`` if unmapped."""

    if not template:
        return None
    template = template.removeprefix("/api") if template.startswith("/api/") else template
    for rule in RULES:
        if method in rule.methods and fnmatchcase(template, rule.pattern):
            return rule
    return None


def body_of(raw: bytes | None) -> dict[str, Any]:
    if not raw or len(raw) > MAX_BODY_BYTES:
        return {}
    try:
        parsed = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def classify(
    event: Any,
    *,
    method: str,
    template: str | None,
    path_params: dict[str, Any],
    body: dict[str, Any],
    poll_header: bool,
) -> str:
    """Fill in ``kind`` and, for a write, ``action``; returns the kind.

    A handler that already said what happened (``record_retrieval``, a job's
    ``job_child``) is left as it is. The route decides first and a page's
    ``x-pheasant-poll`` header second: a header can turn a read into a poll,
    never a write or a question into one.
    """

    rule = rule_for(method, template)
    kind = rule.kind if rule is not None else "unmapped"
    if kind == "read" and poll_header:
        kind = "poll"
    event.attributes.setdefault("kind", kind)
    job = path_params.get("job_id")
    if job:
        # A poll of one job is one of that job's rows (`calls=jobs`, `job=`).
        event.attributes.setdefault("job_id", str(job)[:120])
    if rule is not None and rule.extract is not None and "action" not in event.attributes:
        try:
            event.attributes["action"] = rule.extract(path_params, body)
        except Exception:  # noqa: BLE001 - observation must never fail a request
            pass
    if kind in ("question", "search") and not event.query_text:
        for key in ("question", "query", "request"):
            value = body.get(key)
            if isinstance(value, str) and value:
                event.query_text = value
                break
        else:
            queries = body.get("queries")
            if isinstance(queries, list) and queries:
                event.query_text = joined_queries(queries)
                event.attributes["query_count"] = len(queries)
    return kind


class PollSampler:
    """Which polls become rows: a change, or one every ``interval`` seconds.

    A page polls ``/jobs`` every second while a job runs; one row per poll is
    most of a ledger (98% on production, with internal hops). A poll is
    recorded when its status differs from that caller's previous poll of the
    route, or when ``interval`` has passed since the last one recorded;
    every poll is counted (``pheasant_interaction_polls_total``). Bounded:
    the least recently seen caller is forgotten first.
    """

    def __init__(self, interval: float, *, capacity: int = 10_000) -> None:
        self.interval = float(interval)
        self.capacity = capacity
        self._seen: OrderedDict[tuple[str, str], tuple[int, float]] = OrderedDict()
        self._lock = threading.Lock()

    def admit(self, caller: str, route: str, status: int) -> bool:
        REGISTRY.inc("pheasant_interaction_polls_total", route=route, status=str(status))
        now = time.monotonic()
        key = (caller, route)
        with self._lock:
            previous = self._seen.get(key)
            record = previous is None or previous[0] != status or now - previous[1] >= self.interval
            if record:
                self._seen[key] = (status, now)
            elif previous is not None:
                self._seen[key] = (status, previous[1])
            self._seen.move_to_end(key)
            while len(self._seen) > self.capacity:
                self._seen.popitem(last=False)
        return record
