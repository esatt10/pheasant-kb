from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.registry.kb_names import local_name
from pheasant.security.authorization import PermissionDenied
from pheasant.services import ServiceContext, kb_scope, manage_more
from pheasant.services.errors import ServiceError

GOING, WELL, BADLY = "going", "well", "badly"
SYNC = "sync"
NEVER_STARTED = timedelta(minutes=10)
TOO_LONG = timedelta(hours=6)
_WELL = frozenset({"complete", "completed", "done", "succeeded", "success", "published", "ready"})
_BADLY = frozenset(
    {"failed", "error", "cancelled", "canceled", "stopped", "interrupted", "gone", "lapsed"}
)


@dataclass(frozen=True)
class Seen:
    state: str
    says: str = ""
    link: str = ""


def syncs(sources: Iterable[str]) -> dict[str, Any]:
    named = sorted(set(sources))
    if not named:
        return {}
    return {"kind": SYNC, "sources": named, "at": datetime.now(UTC).isoformat()}


def look(context: ServiceContext, job: Mapping[str, Any]) -> Seen:
    began = _instant(job.get("at"))
    seen = _sync(context, job, began) if job.get("kind") == SYNC else _own(context, job)
    if seen.state == GOING and datetime.now(UTC) - began > TOO_LONG:
        hours = int(TOO_LONG.total_seconds() // 3600)
        return Seen(BADLY, f"It is still running after {hours} hours, so I stopped waiting for it.")
    return seen


def _instant(said: Any) -> datetime:
    try:
        found = datetime.fromisoformat(str(said))
    except ValueError:
        return datetime.now(UTC)
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _own(context: ServiceContext, job: Mapping[str, Any]) -> Seen:
    action = manage_more.offered().get(str(job["do"]))
    if action is None or action.follow is None:
        return Seen(WELL)
    kb_id = str(job["kb_id"])
    try:
        with kb_scope.bound(kb_id):
            told = dict(action.follow(context, kb_id, job["run"]))
    except (ServiceError, PermissionDenied) as exc:
        return Seen(BADLY, str(exc))
    state, link = str(told.get("state") or ""), str(told.get("link") or "")
    if "ended" in told:
        over = told["ended"]
        fine = bool(told.get("ok", True))
    else:
        lowered = state.lower()
        over, fine = lowered in _WELL | _BADLY, lowered in _WELL
    if not over:
        return Seen(GOING, state.replace("_", " "), link)
    return Seen(WELL if fine else BADLY, state.replace("_", " "), link)


def _sync(context: ServiceContext, job: Mapping[str, Any], began: datetime) -> Seen:
    from pheasant.sync.cancellation import running

    ended, bad, count = 0, [], 0
    sources = [str(one) for one in job["sources"]]
    for name in sources:
        if context.state.get_source(name) is None or context.state.source_removed(name):
            bad.append(f"{local_name(name)} is not there any more")
            continue
        if running(context.state, name):
            continue
        last = _last(context, name, began)
        if last is None:
            if datetime.now(UTC) - began > NEVER_STARTED:
                bad.append(f"the sync of {local_name(name)} did not start")
            continue
        if last["status"] in ("failed", "cancelled", "error"):
            how = "was stopped" if last["status"] == "cancelled" else "failed"
            bad.append(f"the sync of {local_name(name)} {how}")
            continue
        ended += 1
        found = context.state.rows("SELECT COUNT(*) AS n FROM artifacts WHERE source_id=?", (name,))
        count += int(found[0]["n"])
    if bad:
        said = "; ".join(bad)
        return Seen(BADLY, f"{said[0].upper()}{said[1:]}.")
    if ended < len(sources):
        said = f"{ended} of {len(sources)} read" if len(sources) > 1 else "Being read"
        return Seen(GOING, said)
    what = local_name(sources[0]) if len(sources) == 1 else f"{len(sources)} sources"
    verb = "is" if len(sources) == 1 else "are"
    documents = "document" if count == 1 else "documents"
    return Seen(WELL, f"{what} {verb} read, {count:,} {documents}.")


def _last(context: ServiceContext, name: str, began: datetime) -> dict[str, Any] | None:
    events = context.state.list_sync_events(name, limit=1)
    if events and events[0].get("finished_at") and _instant(events[0]["finished_at"]) >= began:
        return {"status": str(events[0].get("status") or "")}
    row = context.state.get_source(name) or {}
    indexed = row["last_indexed_at"] if row else None
    if indexed and _instant(indexed) >= began:
        return {"status": "succeeded"}
    return None
