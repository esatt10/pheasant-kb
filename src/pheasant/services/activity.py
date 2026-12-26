from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any

from pheasant.services import ServiceContext
from pheasant.services import index_queue as index_queue_service
from pheasant.services.errors import InvalidRequest

STATES = ("requested", "waiting", "claimed", "running", "stalled", "attention", "done")

OUTCOMES = ("succeeded", "failed", "cancelled", "dead", "published", "partial")

logger = logging.getLogger(__name__)

_PRE_PROGRESS_PHASES = frozenset({"queued", "starting", "claimed"})

MAX_LIMIT = 500


def list_activity(
    context: ServiceContext,
    jobs: Any,
    knowledge_base: str | None = None,
    *,
    limit: int = 50,
    active_only: bool = False,
    request_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    try:
        bounded = int(limit)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(f"limit must be a whole number; got {limit!r}") from exc
    if bounded < 1:
        raise InvalidRequest(f"limit must be at least 1; got {bounded}")
    bounded = min(bounded, MAX_LIMIT)
    queue = index_queue_service.queue_status(
        context,
        knowledge_base,
        limit=bounded,
        now=now or datetime.now(UTC),
        with_depth=False,
    )
    records = jobs.list(limit=bounded)
    scope_id = context.knowledge_base(knowledge_base)
    from pheasant.registry.kb_names import owner_of

    def owns(source: object) -> bool:
        return bool(source) and owner_of(str(source), context.config.knowledge_base_id) == scope_id

    records = [
        record
        for record in records
        if record.get("kind") != "sync"
        or (record.get("targets") and all(owns(name) for name in record["targets"]))
    ]
    queue = {**queue, "tasks": [task for task in queue["tasks"] if owns(task.get("source"))]}
    record_ids = [str(record.get("id")) for record in records if record.get("kind") == "sync"]
    if record_ids:
        task_marks = ",".join("?" for _ in record_ids)
        ledger = context.state.rows(
            "SELECT DISTINCT ON (task_id) id, task_id, source_id FROM sync_requests "
            f"WHERE task_id IN ({task_marks}) "
            "ORDER BY task_id, requested_at DESC",
            tuple(record_ids),
        )
        request_by_task: dict[str, str] = {}
        for row in ledger:
            if owns(row["source_id"]):
                request_by_task.setdefault(str(row["task_id"]), str(row["id"]))
        for record in records:
            if record.get("kind") == "sync" and str(record.get("id")) in request_by_task:
                record["request_id"] = request_by_task[str(record["id"])]
    contributed, unavailable = _extension_items(context, knowledge_base, bounded)
    items = ordered([*compose(records, queue), *contributed])
    if request_id:
        items = [item for item in items if item.get("request_id") == request_id]
        if not items:
            rows = context.state.rows(
                "SELECT id, task_id, source_id, mode, state, requested_at, claimed_by, "
                "finished_at, outcome FROM sync_requests WHERE id=?",
                (request_id,),
            )
            if rows and owns(rows[0]["source_id"]):
                row = rows[0]
                status = str(row["state"] or "")
                queue_state = {
                    "queued": "awaiting_claim",
                    "claimed": "claimed",
                    "dead": "dead",
                    "cancelled": "dead",
                }.get(status, "awaiting_claim")
                item = _from_task(
                    {
                        "task_id": str(row["task_id"]),
                        "request_id": str(row["id"]),
                        "source": str(row["source_id"]),
                        "mode": str(row["mode"]),
                        "claimed_by": row["claimed_by"],
                        "state": queue_state,
                        "enqueued_at": row["requested_at"],
                    },
                    origin_from=None,
                )
                item["started_at"] = row["requested_at"]
                item["finished_at"] = row["finished_at"]
                if status not in {"queued", "claimed"}:
                    item["state"] = "done"
                    item["active"] = False
                    item["outcome"] = {
                        "cancelled": "cancelled",
                        "dead": "dead",
                        "expired": "failed",
                    }.get(status)
                    item["progress"]["detail"] = row["outcome"] or "Final result unavailable"
                items = [item]
    if active_only:
        items = [item for item in items if item["active"]]
    items = items[:bounded]
    _cover(context, items, queue)
    counts = dict.fromkeys(STATES, 0)
    for item in items:
        counts[item["state"]] += 1
    return {
        "knowledge_base": queue["knowledge_base"],
        "states": list(STATES),
        "items": items,
        "counts": counts,
        "active_count": sum(1 for item in items if item["active"]),
        "queue": {
            "enabled": queue["enabled"],
            "backend": queue["backend"],
            "listing": queue["listing"],
            "unlisted_waiting": _unlisted_waiting(queue),
        },
        "unavailable": unavailable,
        "version": version(items),
    }


def _cover(context: ServiceContext, items: list[dict[str, Any]], queue: dict[str, Any]) -> None:
    from pheasant.services import coverage

    try:
        found = coverage.of(context, (item.get("source") for item in items), queue=queue)
    except Exception:  # noqa: BLE001 - what is loading beside each item, never the list
        logger.warning("could not measure how far the listed sources are", exc_info=True)
        found = {}
    for item in items:
        held = found.get(str(item.get("source") or "")) or {}
        item["coverage"] = held.get("coverage")
        item["waiting_for"] = held.get("waiting_for")


def clear_extension_activity(
    context: ServiceContext, knowledge_base: str | None = None, item_id: str | None = None
) -> dict[str, int]:
    from pheasant.extensions import installed_extensions

    context.knowledge_base(knowledge_base)
    hooks = {
        extension.id: extension.clear_activity
        for extension in installed_extensions()
        if extension.clear_activity is not None
    }
    if item_id is None:
        return {"cleared": sum(hook(context, knowledge_base, None) for hook in hooks.values())}
    extension_id, _, entry_id = item_id.partition(":")
    hook = hooks.get(extension_id)
    if hook is None or not entry_id:
        raise InvalidRequest(f"Activity item cannot be cleared: {item_id}")
    return {"cleared": hook(context, knowledge_base, entry_id)}


def compose(records: list[dict[str, Any]], queue: dict[str, Any]) -> list[dict[str, Any]]:
    tasks = list(queue.get("tasks") or []) if queue.get("enabled") else []
    by_id = {str(record.get("id")): record for record in records}
    publications: dict[str, dict[str, Any]] = {}
    for record in records:
        task_id = _published_task(record)
        if task_id:
            publications[task_id] = record

    items: dict[str, dict[str, Any]] = {}
    folded: set[str] = set()
    for task in tasks:
        task_id = str(task.get("task_id") or "")
        job = by_id.get(task_id)
        publication = publications.get(task_id)
        if publication is not None:
            folded.add(str(publication.get("id")))
        if job is not None:
            item = _from_job(job, task=task, origin_from=publication)
        else:
            item = _from_task(task, origin_from=publication)
        items[item["id"]] = item

    for record in records:
        job_id = str(record.get("id"))
        if job_id in items or job_id in folded:
            continue
        task_id = _published_task(record)
        if task_id and task_id in by_id:
            continue
        items[job_id] = _from_job(record)

    for task_id, publication in publications.items():
        target = items.get(task_id)
        if target is not None and target.get("origin") is None:
            target["origin"] = publication.get("origin")

    return ordered(list(items.values()))


def ordered(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    active = sorted(
        (item for item in items if item["active"]),
        key=lambda item: str(item.get("started_at") or ""),
        reverse=True,
    )
    attention = sorted(
        (item for item in items if item["state"] == "attention"),
        key=lambda item: str(item.get("started_at") or ""),
        reverse=True,
    )
    done = sorted(
        (item for item in items if not item["active"] and item["state"] != "attention"),
        key=lambda item: str(item.get("finished_at") or item.get("started_at") or ""),
        reverse=True,
    )
    return active + attention + done


def version(items: list[dict[str, Any]]) -> str:
    steady = [
        {
            **item,
            "waiting_seconds": None,
            "progress": {**item["progress"], "seconds_since_progress": None},
        }
        for item in items
    ]
    payload = json.dumps(steady, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def _from_job(
    job: dict[str, Any],
    *,
    task: dict[str, Any] | None = None,
    origin_from: dict[str, Any] | None = None,
) -> dict[str, Any]:
    progress = dict(job.get("progress") or {})
    sources = list(job.get("sources") or [])
    active = bool(job.get("active"))
    status = str(job.get("status") or "")
    if not active:
        state, outcome = "done", status or "succeeded"
    elif job.get("stalled"):
        state, outcome = "stalled", None
    elif str(progress.get("phase") or "") in _PRE_PROGRESS_PHASES and not progress.get("current"):
        state, outcome = "claimed", None
    else:
        state, outcome = "running", None
    running = next((row for row in sources if row.get("active")), sources[0] if sources else {})
    targets = list(job.get("targets") or [])
    claimed_by = (task or {}).get("claimed_by") or _claimed_by(job)
    return {
        "id": str(job.get("id")),
        "kind": str(job.get("kind") or ""),
        "label": str(job.get("label") or ""),
        "source": _source_of(job.get("kind"), targets),
        "targets": targets,
        "state": state,
        "outcome": outcome,
        "active": active,
        "retry": False,
        "lapsed": False,
        "claimed_by": claimed_by,
        "origin": job.get("origin") or (origin_from or {}).get("origin"),
        "mode": (task or {}).get("mode"),
        "position": None,
        "waiting_seconds": None,
        "progress": {
            "phase": progress.get("phase"),
            "current": progress.get("current"),
            "total": progress.get("total"),
            "fraction": progress.get("fraction"),
            "detail": progress.get("detail"),
            "files_per_second": running.get("files_per_second"),
            "eta_seconds": running.get("eta_seconds"),
            "seconds_since_progress": running.get("seconds_since_progress"),
        },
        "sources": [_source_row(row) for row in sources] if len(sources) > 1 else [],
        "files": _export_files(job),
        "failed_files": int(job.get("failed_files") or 0),
        "error": job.get("error"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "job_id": str(job.get("id")),
        "task_id": (task or {}).get("task_id"),
        "request_id": (task or {}).get("request_id")
        or job.get("request_id")
        or (str(job.get("id")) if job.get("kind") == "sync" else None),
        "extension": None,
        "link": None,
    }


def _from_task(task: dict[str, Any], *, origin_from: dict[str, Any] | None) -> dict[str, Any]:
    queue_state = str(task.get("state") or "")
    if queue_state == "dead":
        state, outcome, active = "done", "dead", False
    elif queue_state == "claimed":
        state, outcome, active = "claimed", None, True
    else:
        state, outcome, active = "waiting", None, True
    source = str(task.get("source") or "")
    mode = str(task.get("mode") or "")
    return {
        "id": str(task.get("task_id")),
        "kind": "sync",
        "label": f"Sync {source}" + (f" ({mode})" if mode and mode != "incremental" else ""),
        "source": source or None,
        "targets": [source] if source else [],
        "state": state,
        "outcome": outcome,
        "active": active,
        "retry": queue_state == "retry_scheduled",
        "lapsed": queue_state == "claim_lapsed",
        "claimed_by": task.get("claimed_by"),
        "origin": (origin_from or {}).get("origin"),
        "mode": mode or None,
        "position": task.get("position"),
        "waiting_seconds": task.get("waiting_seconds"),
        "progress": {
            "phase": queue_state,
            "current": None,
            "total": None,
            "fraction": None,
            "detail": None,
            "files_per_second": None,
            "eta_seconds": None,
            "seconds_since_progress": None,
        },
        "sources": [],
        "files": [],
        "failed_files": 0,
        "error": task.get("last_error"),
        "started_at": task.get("enqueued_at"),
        "finished_at": None,
        "job_id": None,
        "task_id": str(task.get("task_id")),
        "request_id": task.get("request_id"),
        "extension": None,
        "link": None,
        "attempts": task.get("attempts"),
        "max_attempts": task.get("max_attempts"),
    }


def _extension_items(
    context: ServiceContext, knowledge_base: str | None, limit: int
) -> tuple[list[dict[str, Any]], list[str]]:
    from pheasant.extensions import installed_extensions

    items: list[dict[str, Any]] = []
    unavailable: list[str] = []
    for extension in installed_extensions():
        if extension.activity is None:
            continue
        try:
            raw = list(extension.activity(context, knowledge_base, limit))
        except Exception:  # noqa: BLE001 - one extension never fails the list
            logger.warning("activity of extension %s failed", extension.id, exc_info=True)
            unavailable.append(extension.id)
            continue
        for entry in raw:
            item = from_extension(extension.id, entry)
            if item is not None:
                if extension.clear_activity is not None and entry.get(
                    "clearable", not item["active"]
                ):
                    item["clearable"] = True
                items.append(item)
    return items, unavailable


def from_extension(extension_id: str, entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, dict) or not entry.get("id"):
        return None
    state = str(entry.get("state") or "")
    if state not in STATES:
        return None
    active = state not in ("done", "attention")
    outcome = entry.get("outcome") if state == "done" else None
    if outcome is not None and outcome not in OUTCOMES:
        outcome = "failed"
    kind = str(entry.get("kind") or "work")
    return {
        "id": f"{extension_id}:{entry['id']}",
        "kind": f"{extension_id}:{kind}",
        "label": str(entry.get("label") or kind),
        "source": entry.get("source"),
        "targets": [],
        "state": state,
        "outcome": outcome if not active else None,
        "active": active,
        "retry": False,
        "lapsed": False,
        "claimed_by": entry.get("claimed_by"),
        "origin": entry.get("origin"),
        "mode": None,
        "position": None,
        "waiting_seconds": None,
        "progress": {
            "phase": entry.get("phase"),
            "current": None,
            "total": None,
            "fraction": None,
            "detail": entry.get("detail"),
            "files_per_second": None,
            "eta_seconds": None,
            "seconds_since_progress": None,
        },
        "sources": [],
        "files": [],
        "failed_files": 0,
        "error": entry.get("error"),
        "started_at": entry.get("started_at"),
        "finished_at": entry.get("finished_at"),
        "job_id": None,
        "task_id": None,
        "request_id": None,
        "extension": extension_id,
        "link": entry.get("link"),
        **({"attention": entry.get("attention")} if state == "attention" else {}),
    }


def _source_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        key: row.get(key)
        for key in (
            "source",
            "phase",
            "status",
            "current",
            "total",
            "fraction",
            "active",
            "stalled",
        )
    }


def _export_files(job: dict[str, Any]) -> list[dict[str, Any]]:
    if job.get("kind") != "export" or job.get("status") != "succeeded":
        return []
    result = job.get("result") or {}
    files = result.get("files") if isinstance(result, dict) else None
    return [
        {key: entry.get(key) for key in ("part", "filename", "bytes", "documents")}
        for entry in files or []
        if isinstance(entry, dict)
    ]


def _published_task(record: dict[str, Any]) -> str | None:
    if record.get("active") or record.get("kind") != "sync":
        return None
    result = record.get("result")
    if not isinstance(result, dict):
        return None
    task_id = result.get("task_id")
    if task_id and str(result.get("status") or "queued") == "queued":
        return str(task_id)
    return None


def _claimed_by(job: dict[str, Any]) -> str | None:
    detail = str((job.get("progress") or {}).get("detail") or "")
    marker = "Claimed by "
    if detail.startswith(marker):
        return detail[len(marker) :].split(":", 1)[0] or None
    return None


def _source_of(kind: Any, targets: list[str]) -> str | None:
    if kind == "sync" and len(targets) == 1:
        return targets[0]
    if kind == "upload" and targets:
        parts = str(targets[0]).split(":")
        return parts[1] if len(parts) > 2 else None
    return None


def _unlisted_waiting(queue: dict[str, Any]) -> int:
    if not queue.get("enabled") or queue.get("listing") != "unavailable":
        return 0
    depth = queue.get("depth") or {}
    try:
        return max(0, int(depth.get("pending") or 0))
    except (TypeError, ValueError):
        return 0
