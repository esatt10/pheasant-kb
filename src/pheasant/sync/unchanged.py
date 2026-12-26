from __future__ import annotations

import contextvars
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pheasant.persistence import commit_fence
from pheasant.sync import reconcile
from pheasant.sync.fingerprint import SOURCE_SCOPE

logger = logging.getLogger(__name__)

LISTED_SCOPE = "source:{name}:listed_at"
LIST_EVERY = timedelta(hours=24)

_AUTOMATIC: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "pheasant_automatic_check", default=False
)


@contextmanager
def automatic(task: Any) -> Iterator[None]:
    from pheasant.sync.lanes import BULK

    payload = getattr(task, "payload", None) or {}
    token = _AUTOMATIC.set(payload.get("priority") == BULK and not payload.get("full_scan"))
    try:
        yield
    finally:
        _AUTOMATIC.reset(token)


def listed(state: Any, name: str) -> None:
    now = datetime.now(UTC).isoformat()
    state.set_fingerprint(LISTED_SCOPE.format(name=name), now, now)


def commit_held(engine: Any, source: Any, mode: str, fingerprint: str) -> str | None:
    if not _AUTOMATIC.get() or mode != "incremental":
        return None
    state, name = engine.state, source.name
    row = state.get_source(name) or {}
    if row.get("last_status") != "healthy" or not row.get("last_indexed_at"):
        return None
    if state.get_fingerprint(SOURCE_SCOPE.format(name=name)) != fingerprint:
        return None
    seen = state.get_fingerprint(LISTED_SCOPE.format(name=name))
    if not seen or datetime.now(UTC) - datetime.fromisoformat(seen) >= LIST_EVERY:
        return None
    if state.get_fingerprint(engine._ENRICH_DIRTY_SCOPE.format(name=name)):
        return None
    kb = engine.config.knowledge_base_id
    if reconcile.owed(engine, name) or reconcile.unlinked(engine, kb, name):
        return None
    checkpoint = state.get_source_checkpoint(name) or {}
    held = (checkpoint.get("high_watermark") or {}).get("repository") or {}
    commit = held.get("indexed_commit")
    ref = str(held.get("tracking_ref") or "")
    if not held.get("fresh") or not commit or not ref.startswith("refs/remotes/origin/"):
        return None
    from pheasant.connections import for_source
    from pheasant.targets import TargetError, managed_target, remote_head

    target = managed_target(source)
    if target is None or not (Path(target.clone_path or target.path) / ".git").is_dir():
        return None
    branch = "refs/heads/" + ref.removeprefix("refs/remotes/origin/")
    try:
        with for_source(source):
            found = remote_head(target, branch)
    except TargetError:
        return None
    return str(commit) if found == commit else None


def finish(engine: Any, source: Any, commit: str, started_at: str, report: Any) -> Any:
    from pheasant.ingestion.pipeline import utc_now
    from pheasant.sync.engine import SyncResult

    state, name, kb = engine.state, source.name, engine.config.knowledge_base_id
    report("saving", 0, 0, "nothing changed")
    with state.conn:
        commit_fence.check(state)
        mark = commit_fence.MARK.get()
        if mark is not None:
            commit_fence.advance(state, kb, name, seq=mark.seq, stream_seq=mark.stream_seq)
    now = utc_now()
    state.mark_source_indexed(name, now, "healthy")
    held = state.rows("SELECT COUNT(*) AS n FROM artifacts WHERE source_id=?", (name,))
    documents = int(held[0]["n"])
    details = {
        "connector_type": "repository",
        "unchanged_commit": commit,
        "fetched": 0,
        "indexed_artifacts": 0,
        "skipped_artifacts": documents,
    }
    state.append_sync_event(
        state.new_sync_event_id(),
        name,
        "sync.completed",
        "healthy",
        started_at,
        now,
        {"mode": "incremental", "skipped": documents, **details},
    )
    logger.info("%s: still at %s, nothing to read", name, commit[:12])
    return SyncResult(name, 0, documents, *engine._graph_counts(), "healthy", details)
