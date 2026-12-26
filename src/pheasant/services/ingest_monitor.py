from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import commit_fence, reconcile_outbox
from pheasant.services import ServiceContext, kb_scope
from pheasant.services.sync_pipelines import WEB_TYPES
from pheasant.sync import partitions

logger = logging.getLogger(__name__)

MAX_ITEMS = 25

FIX_LABELS = {
    "retry_now": "Retry now",
    "retry_tonight": "Retry tonight",
    "use_rendered": "Use rendered fetch",
    "upload_as_files": "Upload as files",
}

CONNECTOR_TYPES = frozenset({"sharepoint", "gdrive", "google_drive", "onedrive"})
SCHEDULED_TYPES = frozenset({"repository", "gtm_research", *WEB_TYPES})

_SHELL_WORDS = ("script shell", "javascript", "no text", "no_text", "little text")
_BUSY_WORDS = ("403", "429", "503", "502", "504", "timed out", "timeout", "too many", "refused")


_BLOCKED_WORDS = ("401", "403", "forbidden", "unauthorized")


def monitor(context: ServiceContext, knowledge_base: str | None = None) -> dict[str, Any]:
    kb_id = context.knowledge_base(knowledge_base)
    configured = context.config.knowledge_base_id
    owners = {row["partition"]: row["owner"] for row in _owners(context)}
    marks = _watermarks(context, configured)
    lag = reconcile_outbox.lag(context.state, configured)
    owed = set(lag["sources"])
    renderer = _renderer_available()
    measured = _measured(context, configured)
    now = datetime.now(UTC)
    from pheasant.sync.pipeline import one_default_interval

    names = [
        name
        for name in sorted(kb_scope.sources_of(context.state, kb_id, configured))
        if not name.startswith("__")
    ]
    registered = _registered(context, names)
    health, shells = _reading(context, list(registered.values()))
    with one_default_interval(context.config, context.state):
        detection = {name: detection_for(context, registered[name]) for name in names}
        targets = {name: target_for(registered[name], context) for name in names}
    rows = []
    for name in names:
        source = registered[name]
        partition = partitions.partition_of(configured, name)
        mark = marks.get(name)
        rows.append(
            {
                "source": name,
                "type": source.get("type"),
                "lane": {
                    "partition": partition,
                    "owner": owners.get(partition),
                    "reserved": partition in partitions.RESERVED,
                },
                "freshness": {
                    **_freshness(mark, now),
                    "target": targets[name],
                    "measured": measured.get(name),
                    "detection": detection[name],
                },
                "links": {"catching_up": name in owed},
                "unreadable": _unreadable(
                    source, renderer, health.get(name) or {}, shells.get(name) or []
                ),
            }
        )
    _cover(context, kb_id, rows)
    members = _members(context, owners)
    return {
        "knowledge_base": kb_id,
        "indexers": {
            "members": members,
            "active": sum(1 for member in members if member["live"] and member["partitions"]),
            "standby": sum(1 for member in members if member["live"] and not member["partitions"]),
            "partitions": {"total": commit_fence.PARTITIONS, "owned": len(owners)},
        },
        "links": {"pending": lag["pending"], "oldest_seconds": lag["oldest_seconds"]},
        "renderer": renderer,
        "sources": rows,
    }


def _cover(context: ServiceContext, kb_id: str, rows: list[dict[str, Any]]) -> None:
    from pheasant.services import coverage
    from pheasant.services.index_queue import queue_status

    try:
        queue = queue_status(context, kb_id, limit=500, with_depth=False)
    except Exception:  # noqa: BLE001 - no queue to read, no place in it to name
        logger.debug("ingest monitor could not read the queue", exc_info=True)
        queue = None
    found = coverage.of(context, (row["source"] for row in rows), queue=queue)
    for row in rows:
        row.update(found.get(row["source"]) or {"coverage": None, "waiting_for": None})


def detection_for(context: ServiceContext, source: dict[str, Any]) -> dict[str, Any]:
    from pheasant.services.sync_pipelines import (
        WATCHED_TYPES,
        _schedule,
        _source_config,
        _web_schedule,
    )

    name = str(source["name"])
    kind = str(source.get("type") or "")
    config = _source_config(context, name)
    schedule = _schedule(context, config, kind) if config is not None else None
    scheduler = context.config.sync.scheduler
    if not scheduler.enabled or scheduler.interval_seconds <= 0:
        triggers = []
        if (
            kind in WATCHED_TYPES
            and config is not None
            and getattr(config.sync, "on_file_change", False)
        ):
            triggers.append("file change")
        if (
            kind == "repository"
            and config is not None
            and getattr(config.sync, "on_git_commit", False)
        ):
            triggers.append("git commit")
        schedule = {
            "mode": "triggers" if triggers else "disabled",
            "label": f"{' / '.join(triggers)} · scheduler disabled"
            if triggers
            else "Scheduler disabled",
        }
    checked = []
    coverage = None
    if kind in WEB_TYPES:
        validators, watermark = _web_schedule(context, name)
        for entry in validators.values():
            if entry.get("status") in (200, 304) and isinstance(
                entry.get("checked_at"), int | float
            ):
                checked.append(float(entry["checked_at"]))
        coverage = {"checked": len(checked), "listed": watermark.get("item_count")}
    provider_at = datetime.fromtimestamp(max(checked), UTC).isoformat() if checked else None
    detection_mode = schedule.get("mode") if schedule else "unknown"
    if kind in {"sharepoint", "gdrive", "google_drive", "onedrive"}:
        _, watermark = _web_schedule(context, name)
        delta_meta = watermark.get("delta") or {}
        if delta_meta.get("last_provider_check_at"):
            provider_at = delta_meta.get("last_provider_check_at")
            detection_mode = "delta"
    from pheasant.services import push_capture

    state = getattr(context, "state", None)
    pushed = push_capture.last_push(state, name) if state is not None else None
    last_push_at = pushed.get("last_push_at") if pushed else None
    if last_push_at:
        detection_mode = "push"
        if not provider_at or str(last_push_at) > str(provider_at):
            provider_at = last_push_at
    return {
        "mode": detection_mode,
        "schedule": schedule.get("label") if schedule else "Unknown",
        "last_provider_check_at": provider_at,
        "last_push_at": last_push_at,
        "coverage": coverage,
    }


def target_for(source: dict[str, Any], context: ServiceContext | None = None) -> dict[str, Any]:
    kind = str(source.get("type") or "")
    if kind in CONNECTOR_TYPES:
        label = "Scheduled checks"
        if context is not None:
            from pheasant.services.sync_pipelines import _schedule, _source_config

            scheduler = context.config.sync.scheduler
            config = _source_config(context, source["name"])
            if not scheduler.enabled or scheduler.interval_seconds <= 0:
                label = "Scheduled checks disabled"
            elif config is not None:
                schedule = _schedule(context, config, kind)
                label = schedule["label"]
                if schedule["mode"] == "triggers":
                    label = f"Scheduled checks: {label.lower()}"
        return {"kind": "scheduled", "seconds": None, "label": label}
    if kind in SCHEDULED_TYPES:
        return {"kind": "scheduled", "seconds": None, "label": "Scheduled sync"}
    return {"kind": "pushed", "seconds": None, "label": "Indexed after submission"}


def _measured(context: ServiceContext, kb_id: str) -> dict[str, dict[str, Any]]:
    from pheasant.persistence import document_timings

    try:
        summary = document_timings.summary(context.state, kb_id, hours=24.0)
    except Exception:  # noqa: BLE001 - a label beside the target, never the monitor's failure
        logger.debug("indexing timings unavailable for the monitor", exc_info=True)
        return {}
    found = {}
    for row in summary.get("sources") or []:
        total = (row.get("stages") or {}).get("total_ms") or {}
        if not total.get("count"):
            continue
        found[str(row["source"])] = {
            "p50_seconds": _seconds(total.get("p50")),
            "p95_seconds": _seconds(total.get("p95")),
            "p50_visible_ms": total.get("p50"),
            "p95_visible_ms": total.get("p95"),
            "documents": int(total["count"]),
        }
    return found


def _seconds(ms: Any) -> float | None:
    return None if ms is None else round(float(ms) / 1000.0, 1)


def fixes_for(source_type: str | None, error: str | None, *, renderer: bool) -> list[dict]:
    web = str(source_type or "") in WEB_TYPES
    text = (error or "").lower()
    actions = ["retry_now"]
    if web and any(word in text for word in _BUSY_WORDS):
        actions.append("retry_tonight")
    if web and renderer and any(word in text for word in _SHELL_WORDS + _BLOCKED_WORDS):
        actions.append("use_rendered")
    actions.append("upload_as_files")
    return [{"action": action, "label": FIX_LABELS[action]} for action in actions]


def _registered(context: ServiceContext, names: list[str]) -> dict[str, dict[str, Any]]:
    if not names:
        return {}
    clause, params = context.state.dialect.in_clause("name", names)
    found = {
        str(row["name"]): dict(row)
        for row in context.state.rows(f"SELECT * FROM sources WHERE {clause}", tuple(params))
    }
    return {name: found.get(name) or {"name": name} for name in names}


def _reading(
    context: ServiceContext, sources: list[dict[str, Any]]
) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
    from pheasant.sync.checkpoint_view import views
    from pheasant.sync.health import health_by_source

    try:
        health = health_by_source(context.state, sources)
    except Exception:  # noqa: BLE001 - the monitor still says what it knows
        logger.warning("ingest monitor could not score its sources", exc_info=True)
        health = {}
    try:
        seen = views(context.state, [str(source["name"]) for source in sources])
    except Exception:  # noqa: BLE001 - no checkpoints, no shells
        logger.warning("ingest monitor could not read checkpoints", exc_info=True)
        seen = {}
    return health, {name: sorted(view.script_shells) for name, view in seen.items()}


def _unreadable(
    source: dict[str, Any], renderer: bool, health: dict[str, Any], shells: list[str]
) -> dict[str, Any]:
    kind = source.get("type")
    items = [
        {
            "path": item.get("path"),
            "error": item.get("error"),
            "reason": "unreadable",
            "fixes": fixes_for(kind, item.get("error"), renderer=renderer),
        }
        for item in (health.get("unreadable_sample") or [])
    ]
    for url in shells[: max(0, MAX_ITEMS - len(items))]:
        error = "the server sent a script shell: almost no text without running the page"
        items.append(
            {
                "path": url,
                "error": error,
                "reason": "script_shell",
                "fixes": fixes_for(kind, error, renderer=renderer),
            }
        )
    total = int(health.get("unreadable") or 0) + len(shells)
    return {"total": max(total, len(items)), "items": items[:MAX_ITEMS]}


def _freshness(mark: dict[str, Any] | None, now: datetime) -> dict[str, Any]:
    if not mark:
        return {"committed_at": None, "seconds": None, "seq": None}
    stamp = mark.get("committed_at")
    try:
        seconds = max(0.0, (now - datetime.fromisoformat(str(stamp))).total_seconds())
    except (TypeError, ValueError):
        seconds = None
    return {
        "committed_at": stamp,
        "seconds": None if seconds is None else round(seconds, 1),
        "seq": mark.get("seq"),
    }


def _watermarks(context: ServiceContext, kb_id: str) -> dict[str, dict[str, Any]]:
    try:
        return commit_fence.watermarks(context.state, kb_id)
    except Exception:  # noqa: BLE001 - a region before the fence has none
        logger.warning("ingest monitor could not read watermarks", exc_info=True)
        return {}


def _owners(context: ServiceContext) -> list[dict[str, Any]]:
    try:
        return [row for row in commit_fence.owners(context.state) if row["owner"]]
    except Exception:  # noqa: BLE001 - no partitions: one indexer, unfenced
        logger.warning("ingest monitor could not read partition owners", exc_info=True)
        return []


def _members(context: ServiceContext, owners: dict[int, str]) -> list[dict[str, Any]]:
    try:
        rows = context.state.rows("SELECT owner, heartbeat_at FROM indexer_members ORDER BY owner")
    except Exception:  # noqa: BLE001 - no members table before the fence
        logger.warning("ingest monitor could not read indexer members", exc_info=True)
        rows = []
    now = datetime.now(UTC)
    counts: dict[str, int] = {}
    for owner in owners.values():
        counts[owner] = counts.get(owner, 0) + 1
    seen = {str(row["owner"]) for row in rows}
    members = [
        {
            "owner": str(row["owner"]),
            "heartbeat_at": row["heartbeat_at"],
            "partitions": counts.get(str(row["owner"]), 0),
            "live": not partitions.stale(row["heartbeat_at"], now, partitions.LEASE_SECONDS),
        }
        for row in rows
    ]
    members.extend(
        {"owner": owner, "heartbeat_at": None, "partitions": count, "live": False}
        for owner, count in sorted(counts.items())
        if owner not in seen
    )
    return members


def _renderer_available() -> bool:
    from pheasant.extensions import page_renderer

    try:
        return page_renderer() is not None
    except Exception:  # noqa: BLE001 - no renderer
        return False
