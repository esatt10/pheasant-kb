"""What ingestion is doing, source by source: Activity's ingest monitor.

One read for the UI's monitor and MCP ``get_ingest_monitor`` (HTTP ``GET
/ingest/monitor``). Per source it says which lane carries its writes (its
index partition and the indexer that owns it, `sync/partitions.py`), how
fresh what a search reads is (the source's watermark,
`persistence/commit_fence.py`), whether its links to other sources are still
being drawn (`persistence/reconcile_outbox.py`), and what could not be read,
each with the fixes that apply to it. Running work and its progress are
Activity's own items (`services/activity.py`), which the UI already holds;
this does not repeat them.

A fix is named only where it can work: *Use rendered fetch* only for a web
page whose server sent a script shell (or nothing readable) and only when a
page renderer is installed (`Extension.page_renderer`); *Retry tonight* only
for a web page, because only a web page has a schedule of its own. The fixes
are existing operations: ``recheck_documents`` (now or tonight),
``configure_sync_pipeline`` with ``fetch: rendered``, and an upload.

Read-only, several indexed reads per source; no model, no queue call.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import commit_fence, reconcile_outbox
from pheasant.services import ServiceContext, kb_scope
from pheasant.services.sync_pipelines import WEB_TYPES
from pheasant.sync import partitions

logger = logging.getLogger(__name__)

#: Unreadable items listed per source; the total is always said.
MAX_ITEMS = 25

FIX_LABELS = {
    "retry_now": "Retry now",
    "retry_tonight": "Retry tonight",
    "use_rendered": "Use rendered fetch",
    "upload_as_files": "Upload as files",
}

#: Report the update mechanism separately from measured sync time.
CONNECTOR_TYPES = frozenset({"sharepoint", "gdrive", "google_drive", "onedrive"})
SCHEDULED_TYPES = frozenset({"repository", "gtm_research", *WEB_TYPES})

#: Words in a read failure that say the server sent no readable page.
_SHELL_WORDS = ("script shell", "javascript", "no text", "no_text", "little text")
#: Words that say the server refused or was busy: worth asking again later.
_BUSY_WORDS = ("403", "429", "503", "502", "504", "timed out", "timeout", "too many", "refused")


_BLOCKED_WORDS = ("401", "403", "forbidden", "unauthorized")


def monitor(context: ServiceContext, knowledge_base: str | None = None) -> dict[str, Any]:
    """Lanes, freshness, link lag and unreadable items for every source of a knowledge base."""

    kb_id = context.knowledge_base(knowledge_base)
    configured = context.config.knowledge_base_id
    owners = {row["partition"]: row["owner"] for row in _owners(context)}
    marks = _watermarks(context, configured)
    lag = reconcile_outbox.lag(context.state, configured)
    owed = set(lag["sources"])
    renderer = _renderer_available()
    measured = _measured(context, configured)
    now = datetime.now(UTC)
    rows = []
    for name in sorted(kb_scope.sources_of(context.state, kb_id, configured)):
        if name.startswith("__"):
            continue
        source = context.state.get_source(name) or {"name": name}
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
                    "target": target_for(source, context),
                    "measured": measured.get(name),
                    "detection": detection_for(context, source),
                },
                "links": {"catching_up": name in owed},
                "unreadable": _unreadable(context, source, renderer),
            }
        )
    members = _members(context, owners)
    return {
        "knowledge_base": kb_id,
        "indexers": {
            "members": members,
            # A member past its lease is gone, not standing by: on prod the
            # revision a rollout replaced was counted "standby" for good.
            "active": sum(1 for member in members if member["live"] and member["partitions"]),
            "standby": sum(1 for member in members if member["live"] and not member["partitions"]),
            "partitions": {"total": commit_fence.PARTITIONS, "owned": len(owners)},
        },
        "links": {"pending": lag["pending"], "oldest_seconds": lag["oldest_seconds"]},
        "renderer": renderer,
        "sources": rows,
    }


def detection_for(context: ServiceContext, source: dict[str, Any]) -> dict[str, Any]:
    """Describe configured detection and only provider checks actually recorded."""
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
    """Describe the update mechanism without promising a latency."""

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
    # Cold starts and publication time vary. The actual sample is separate.
    return {"kind": "pushed", "seconds": None, "label": "Indexed after submission"}


def _measured(context: ServiceContext, kb_id: str) -> dict[str, dict[str, Any]]:
    """Time to sync end over the last day, per source: p50, p95, documents."""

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
    """The fixes that can work for one item that did not read."""

    web = str(source_type or "") in WEB_TYPES
    text = (error or "").lower()
    actions = ["retry_now"]
    if web and any(word in text for word in _BUSY_WORDS):
        actions.append("retry_tonight")
    if web and renderer and any(word in text for word in _SHELL_WORDS + _BLOCKED_WORDS):
        actions.append("use_rendered")
    actions.append("upload_as_files")
    return [{"action": action, "label": FIX_LABELS[action]} for action in actions]


def _unreadable(context: ServiceContext, source: dict[str, Any], renderer: bool) -> dict[str, Any]:
    from pheasant.sync.health import script_shells, source_health

    try:
        health = source_health(context.state, source) or {}
    except Exception:  # noqa: BLE001 - a source with no sync yet has no health
        health = {}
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
    try:
        shells = sorted(script_shells(context.state, str(source["name"])))
    except Exception:  # noqa: BLE001 - no checkpoint, no shells
        shells = []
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
        # Said, never silent: on prod an empty answer here read as "no indexer".
        logger.warning("ingest monitor could not read watermarks", exc_info=True)
        return {}


def _owners(context: ServiceContext) -> list[dict[str, Any]]:
    try:
        return [row for row in commit_fence.owners(context.state) if row["owner"]]
    except Exception:  # noqa: BLE001 - no partitions: one indexer, unfenced
        # Said, never silent: on prod an empty answer here read as "no indexer".
        logger.warning("ingest monitor could not read partition owners", exc_info=True)
        return []


def _members(context: ServiceContext, owners: dict[int, str]) -> list[dict[str, Any]]:
    try:
        rows = context.state.rows("SELECT owner, heartbeat_at FROM indexer_members ORDER BY owner")
    except Exception:  # noqa: BLE001 - no members table before the fence
        # Said, never silent: on prod an empty answer here read as "no indexer".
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
    # A partition held by an owner whose membership row is gone is still held.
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
