"""Activity: every action's one record, from requested to claimed to done.

Before this a sync was reported in three places that each knew half of it.
Until an indexer claimed it, the work existed only as a row in the index queue
(``GET /queue``, MCP ``get_index_queue``); afterwards it was a job in the
registry (``GET /jobs``, MCP ``get_job``). The UI stitched the two together in
a region banner, a jobs tray and the Syncs page, each with its own wording, and
an agent could follow a job but could not see the interval before it existed.

The list is a **read model** over the two. It adds no job store: every item
is computed on each call from :class:`pheasant.jobs.JobRegistry` (which already holds sync,
upload, export, compose, research, evaluation and tuning jobs, local or shared
across processes) and :func:`pheasant.services.index_queue.queue_status`.
Retry and cancel stay where they are (``services.sync_control``).

Each item carries one ``state``, named once, in the order a sync passes them:

* ``requested`` -- the caller pressed the button and the server has not
  answered yet. Only a client ever shows this (the UI's optimistic row); the
  server's answer replaces it. Kept in :data:`STATES` so every surface spells
  the lifecycle the same way.
* ``waiting`` -- published and not yet claimed (``awaiting_claim``), given back
  for a retry (``retry_scheduled``, ``retry: true``), or claimed by an indexer
  that stopped heartbeating and will be redelivered (``claim_lapsed``,
  ``lapsed: true``).
* ``claimed`` -- an indexer holds it and has not reported progress yet.
* ``running`` -- progress is arriving.
* ``stalled`` -- active, and no progress for longer than the registry's stall
  threshold (``jobs.STALL_AFTER_SECONDS``).
* ``done`` -- terminal. ``outcome`` says how: ``succeeded``, ``failed``,
  ``cancelled``, ``dead`` (the queue ran out of attempts) or ``published`` (a
  placeholder that only recorded a publication whose task is no longer
  visible from here).

**One id from request to done.** The indexer that claims a queue task creates
its job with the task's id (`cli.py`), so an item keeps the same ``id`` as it
moves from ``waiting`` to ``done``; a UI row and an agent's poll never see the
work change identity. A finished job that only recorded a publication (MCP
``start_sync_source`` on a role-split region) is folded into its task, and
lends it its ``origin``.

**Origin** is the surface that started the work (``ui``, ``api``, ``mcp``,
``cli``...), recorded on the job from the call's interaction context when it
was created, or ``None`` where no surface was in scope (a scheduled sync, or a
task published before this field existed).

**Extensions** add their own work through ``Extension.activity``
(``pheasant/extensions.py``): the harness lists its runs, so a run started
from the chat shows beside the sync it waits on. Their items carry
``kind: "<extension>:<kind>"`` and a ``link`` to the extension's own page.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any

from pheasant.services import ServiceContext
from pheasant.services import index_queue as index_queue_service
from pheasant.services.errors import InvalidRequest

#: Every state an item can be in, in lifecycle order.
STATES = ("requested", "waiting", "claimed", "running", "stalled", "done")

#: Terminal outcomes an item in ``done`` can carry. ``partial`` is an
#: extension's: a harness run that delivered some of what it was asked for.
OUTCOMES = ("succeeded", "failed", "cancelled", "dead", "published", "partial")

logger = logging.getLogger(__name__)

#: Phases a job reports before any real progress: it is claimed, not running.
_PRE_PROGRESS_PHASES = frozenset({"queued", "starting", "claimed"})

#: Most items one call returns.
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
    """Every action as one item, active first (newest first), then finished ones."""

    try:
        bounded = int(limit)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(f"limit must be a whole number; got {limit!r}") from exc
    if bounded < 1:
        raise InvalidRequest(f"limit must be at least 1; got {bounded}")
    bounded = min(bounded, MAX_LIMIT)
    # The retained ledger covers receipts outside the recent snapshot.
    queue = index_queue_service.queue_status(
        context,
        knowledge_base,
        limit=bounded,
        now=now or datetime.now(UTC),
    )
    records = jobs.list(limit=bounded)
    # The queue row disappears after ack, while its sync_requests row is kept
    # for a week. Reattach that id to completed indexer jobs so the receipt is
    # stable at every point in the lifecycle.
    scope_id = context.knowledge_base(knowledge_base)
    from pheasant.registry.kb_names import owner_of

    def owns(source: object) -> bool:
        return bool(source) and owner_of(str(source), context.config.knowledge_base_id) == scope_id

    # The job registry is shared by a region, but a sync belongs to exactly
    # one KB. Keep its source targets inside the requested KB before joining
    # them to the queue or ledger.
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
            # The activity feed is bounded and finished job rows can be
            # evicted. A ledger receipt remains directly resolvable for its
            # retention period, but only inside the KB that owns its source.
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
                    # Ledger outcomes can be free text (including a folded
                    # request). Acknowledgement alone cannot prove success.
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
            # Counted but not listed (JetStream without its ledger): still
            # waiting, so still said, never reported as an empty backlog.
            "unlisted_waiting": _unlisted_waiting(queue),
        },
        "unavailable": unavailable,
        "version": version(items),
    }


def clear_extension_activity(
    context: ServiceContext, knowledge_base: str | None = None, item_id: str | None = None
) -> dict[str, int]:
    """Dismiss only finished extension Activity, leaving its records intact."""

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
    """Join job records and queue tasks into items. Pure: no I/O, no clock."""

    tasks = list(queue.get("tasks") or []) if queue.get("enabled") else []
    by_id = {str(record.get("id")): record for record in records}
    # A finished job whose result names the task it published: the request
    # half of a sync whose work half is (or will be) the task and its job.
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
            # Its task's own job is listed (claimed, maybe finished): that job
            # is the item, and this one only lends it where it came from.
            continue
        items[job_id] = _from_job(record)

    for task_id, publication in publications.items():
        target = items.get(task_id)
        if target is not None and target.get("origin") is None:
            target["origin"] = publication.get("origin")

    return ordered(list(items.values()))


def ordered(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Active items first, newest first; then finished ones, latest first."""

    active = sorted(
        (item for item in items if item["active"]),
        key=lambda item: str(item.get("started_at") or ""),
        reverse=True,
    )
    done = sorted(
        (item for item in items if not item["active"]),
        key=lambda item: str(item.get("finished_at") or item.get("started_at") or ""),
        reverse=True,
    )
    return active + done


def version(items: list[dict[str, Any]]) -> str:
    """A short digest of what a reader would see: the stream's event id.

    Equal versions mean nothing a person could notice has changed, so a
    reconnecting reader that sends its last version (``Last-Event-ID``) is
    not sent the same snapshot again. The two clocks that tick on their own
    (``waiting_seconds`` and ``seconds_since_progress``) are left out: a
    reader counts them up from ``started_at`` itself, and a stream that sent
    a snapshot every half second only because a clock moved would be polling
    by another name.
    """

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
        # Broken out only for a job over several sources: for one source the
        # rollup and the row say the same thing.
        "sources": [_source_row(row) for row in sources] if len(sources) > 1 else [],
        "files": _export_files(job),
        "failed_files": int(job.get("failed_files") or 0),
        "error": job.get("error"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "job_id": str(job.get("id")),
        "task_id": (task or {}).get("task_id"),
        # Local synchronous work has no queue ledger row; its persistent job
        # id is the receipt. Queued work keeps the ledger id across claim.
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
                if extension.clear_activity is not None and not item["active"]:
                    item["clearable"] = True
                items.append(item)
    return items, unavailable


def from_extension(extension_id: str, entry: Any) -> dict[str, Any] | None:
    """An extension's item in the core shape; ``None`` for one that does not fit it."""

    if not isinstance(entry, dict) or not entry.get("id"):
        return None
    state = str(entry.get("state") or "")
    if state not in STATES:
        return None
    active = state != "done"
    outcome = entry.get("outcome") if not active else None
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
    """A finished export's files, so a reader can save them without ``/jobs``."""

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
    """The queue task a finished job only published, if that is all it did."""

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
    """``Claimed by host:pid:uuid`` in the indexer's first progress line."""

    detail = str((job.get("progress") or {}).get("detail") or "")
    marker = "Claimed by "
    if detail.startswith(marker):
        return detail[len(marker) :].split(":", 1)[0] or None
    return None


def _source_of(kind: Any, targets: list[str]) -> str | None:
    if kind == "sync" and len(targets) == 1:
        return targets[0]
    if kind == "upload" and targets:
        # ``upload:<source>:<key>`` (`api/upload_jobs.py`). An export's target
        # is ``export:<key>`` and names no source, so it has none here.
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
