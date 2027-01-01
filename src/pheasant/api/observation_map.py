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
    return {}


@dataclass(frozen=True)
class Rule:
    methods: frozenset[str]
    pattern: str
    kind: str
    extract: Extractor | None = None


def _r(methods: frozenset[str], pattern: str, kind: str, extract: Extractor | None = None) -> Rule:
    return Rule(methods, pattern, kind, extract)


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
    "/research/workspace",
    "/assistant/reuse/settings",
    "/search/embeddings",
    "/sync/pipelines/defaults",
    "/sync/pipelines/*",
    "/tuning/pinned",
    "/live-sources/settings",
    "/workplace/settings",
    "/guard/policy",
)

_BUILDER_QUESTIONS = (
    "/builder/summary",
    "/compositions/ask",
    "/pilot/tasks/{task_id}/ask",
)
_BUILDER_SEARCHES = (
    "/builder/concepts",
    "/compositions/search",
    "/pilot/tasks/{task_id}/search",
)
_BUILDER_POST_READS = (
    "/composition-history/compare",
    "/evidence/compare",
    "/pilot/tasks/{task_id}/history-compare",
)
_BUILDER_READS = (
    "/builder/models",
    "/composition-evidence-by-document",
    "/composition-evidence/{run_id}",
    "/composition-history",
    "/composition-history/{run_id}",
    "/composition-history/{run_id}/replay",
    "/pilot/boards",
    "/pilot/boards/{board_id}",
    "/pilot/boards/{board_id}/proposals",
    "/pilot/entities/{entity_id}",
    "/pilot/tasks/{task_id}",
    "/pilot/tasks/{task_id}/evidence/{run_id}",
    "/pilot/tasks/{task_id}/history",
    "/pilot/tasks/{task_id}/history/{run_id}",
    "/pilot/tasks/{task_id}/history/{run_id}/replay",
    "/scopes",
    "/scopes/{scope_id}/explain",
)
_BUILDER_WRITES = (
    "/builder/canvas",
    "/pilot/boards",
    "/pilot/boards/{board_id}/operations",
    "/pilot/boards/{board_id}/proposals",
    "/pilot/boards/{board_id}/proposals/{proposal_id}/accept",
    "/pilot/boards/{board_id}/proposals/{proposal_id}/dismiss",
    "/pilot/entity-operations/{operation_id}/undo",
    "/pilot/entity-plans",
    "/pilot/entity-plans/{operation_id}/apply",
    "/pilot/tasks",
    "/pilot/tasks/{task_id}/end",
    "/pilot/tasks/{task_id}/extend",
    "/pilot/tasks/{task_id}/promotion-apply",
    "/pilot/tasks/{task_id}/promotion-preview",
    "/scope-operations/{operation_id}/undo",
    "/scope-plans",
    "/scope-plans/split",
    "/scope-plans/union",
    "/scope-plans/{plan_id}/apply",
)
_POST = frozenset({"POST"})

RULES: tuple[Rule, ...] = (
    _r(ANY, "/internal/*", "internal"),
    *(_r(_POST, path, "question") for path in _BUILDER_QUESTIONS),
    *(_r(_POST, path, "search") for path in _BUILDER_SEARCHES),
    *(_r(_POST, path, "read") for path in _BUILDER_POST_READS),
    *(_r(READS, path, "read") for path in _BUILDER_READS),
    *(_r(_POST, path, "action", summary) for path in _BUILDER_WRITES),
    _r(frozenset({"DELETE"}), "/builder/models/*", "action", summary),
    _r(ANY, "/a2a/*", "read"),
    _r(ANY, "/.well-known/*", "poll"),
    _r(_POST, "/agents/*/ask", "question"),
    _r(WRITES, "/assistant/chat", "question"),
    _r(WRITES, "/assistant/chat/stream", "question"),
    _r(WRITES, "/assistant/assess", "question"),
    _r(WRITES, "/assistant/visual", "question"),
    _r(WRITES, "/search", "search"),
    _r(WRITES, "/search/batch", "search"),
    _r(WRITES, "/relevant-files", "search"),
    _r(_POST, "/briefs", "search"),
    _r(_POST, "/briefs/hook", "search"),
    _r(_POST, "/schedules/try", "question"),
    _r(_POST, "/speech/script", "read"),
    _r(READS, "/changes", "poll"),
    _r(READS, "/usage*", "admin_read"),
    _r(READS, "/speed", "admin_read"),
    _r(READS, "/assistant/answers/*", "poll"),
    _r(READS, "/research/exa/*", "admin_read"),
    _r(READS, "/access*", "admin_read"),
    _r(READS, "/audit*", "admin_read"),
    _r(READS, "/jobs", "poll"),
    _r(READS, "/jobs/*", "poll"),
    _r(READS, "/queue", "poll"),
    _r(READS, "/indexing/timings", "poll"),
    _r(READS, "/activity", "poll"),
    _r(READS, "/activity/*", "poll"),
    _r(READS, "/overview", "poll"),
    _r(READS, "/knowledge-base/overview", "poll"),
    _r(READS, "/region/status", "poll"),
    _r(READS, "/region/upkeep", "poll"),
    _r(READS, "/sync/status", "poll"),
    _r(READS, "/ingest/status", "poll"),
    _r(READS, "/ingest/monitor", "poll"),
    _r(READS, "/evaluation/status", "poll"),
    _r(READS, "/tuning/status", "poll"),
    _r(READS, "/assistant/status", "poll"),
    _r(READS, "/sources/*/wait", "poll"),
    _r(READS, "/visibility/wait", "poll"),
    _r(frozenset({"POST"}), "/sources", "action", source_created),
    _r(frozenset({"POST"}), "/sources/quick-add", "action", source_created),
    _r(frozenset({"POST", "DELETE"}), "/assistant/key", "action", key_change),
    *(_r(frozenset({"PUT", "PATCH"}), pattern, "action", changed_keys) for pattern in _SETTINGS),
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
            "/corrections",
            "/documents",
            "/drafts",
            "/entities",
            "/evaluation",
            "/evidence",
            "/extensions",
            "/federation",
            "/feedback",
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
            "/agents",
            "/agent",
            "/approvals",
            "/kb",
            "/admin/settings",
            "/admin/needs",
            "/held",
            "/agent-jobs",
            "/briefs",
            "/changes",
            "/prepared",
            "/schedules",
            "/speech",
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
            "/gtm",
            "/workplace",
            "/workspaces",
            "/me",
            "/captures",
            "/capture-guide",
            "/trail",
            "/ai-history",
            "/browser-jobs",
            "/agent-searches",
        )
        for rule in (
            _r(READS, family, "read"),
            _r(READS, family + "/*", "read"),
            _r(WRITES, family, "action", summary),
            _r(WRITES, family + "/*", "action", summary),
        )
    ),
    _r(READS, "/docs*", "read"),
    _r(READS, "/openapi.json", "read"),
    _r(READS, "/redoc", "read"),
    _r(READS, "/mcp/info", "read"),
    _r(ANY, "/mcp", "read"),
    _r(READS, "/health", "poll"),
    _r(READS, "/ready", "poll"),
    _r(READS, "/metrics", "poll"),
)


def rule_for(method: str, template: str | None) -> Rule | None:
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
    rule = rule_for(method, template)
    kind = rule.kind if rule is not None else "unmapped"
    if kind == "read" and poll_header:
        kind = "poll"
    event.attributes.setdefault("kind", kind)
    job = path_params.get("job_id")
    if job:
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
