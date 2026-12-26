from __future__ import annotations

import itertools
import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

from pheasant.persistence import pack_tables
from pheasant.sync import request_ledger as requests
from pheasant.sync.cancellation import (
    EXPIRED_HEARTBEAT,
    SUPERVISOR_ENV,
    WATCH_INTERVAL_SECONDS,
    _now,
)

logger = logging.getLogger(__name__)

DEFAULT_CANCEL_GRACE_SECONDS = 60.0

ACKNOWLEDGED_PHASES = frozenset({"cancelling", "saving"})


class CancelWatch:
    def __init__(
        self,
        state: Any,
        source_id: str,
        request_id: str | None = None,
        *,
        grace_s: float = DEFAULT_CANCEL_GRACE_SECONDS,
        poll_interval_s: float = WATCH_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.state = state
        self.source_id = source_id
        self.request_id = request_id
        self.grace_s = float(grace_s)
        self.poll_interval_s = float(poll_interval_s)
        self._clock = clock
        self.token = uuid.uuid4().hex
        self.owner: str | None = None
        self.seen_at: float | None = None
        self.acknowledged = False
        self.last_phase: str | None = None
        self.requested_by = ""
        self.reason = ""
        self._next_poll = 0.0

    @property
    def enabled(self) -> bool:
        return self.grace_s > 0 and self.state is not None

    def child_env(self) -> dict[str, str]:
        return {SUPERVISOR_ENV: self.token}

    def find_owner(self) -> str | None:
        if self.owner is None:
            try:
                run = self.state.rows(
                    "SELECT owner FROM sync_runs WHERE source_id=? AND run_id LIKE ?",
                    (self.source_id, f"{self.token}.%"),
                )
                self.owner = str(run[0]["owner"]) if run else None
            except Exception:  # noqa: BLE001
                logger.debug("could not read the run of %s", self.source_id, exc_info=True)
        return self.owner

    def note_phase(self, phase: Any) -> None:
        if phase:
            self.last_phase = str(phase)
            if self.last_phase in ACKNOWLEDGED_PHASES:
                self.acknowledged = True

    def overdue(self) -> bool:
        if not self.enabled or self.acknowledged:
            return False
        now = self._clock()
        if self.seen_at is None:
            if now < self._next_poll:
                return False
            self._next_poll = now + self.poll_interval_s
            if not self._requested():
                return False
            self.seen_at = now
            logger.info(
                "Sync of %s was cancelled by %s; ending its worker in %.0fs unless it stops",
                self.source_id,
                self.requested_by,
                self.grace_s,
            )
        return now - self.seen_at >= self.grace_s

    def _requested(self) -> bool:
        try:
            rows: list[Any] = []
            run = self.state.rows(
                "SELECT owner, cancel_requested_at, cancel_requested_by, cancel_reason "
                "FROM sync_runs WHERE source_id=? AND run_id LIKE ?",
                (self.source_id, f"{self.token}.%"),
            )
            if run:
                self.owner = str(run[0]["owner"])
                if run[0]["cancel_requested_at"]:
                    rows = run
            if not rows and self.request_id:
                ledger = requests.cancel_of(self.state, self.request_id)
                rows = [ledger] if ledger else []
        except Exception:  # noqa: BLE001 - an unreadable request is no request
            logger.debug("cancel watch for %s failed", self.source_id, exc_info=True)
            return False
        if not rows:
            return False
        self.requested_by = str(rows[0]["cancel_requested_by"] or "a caller")
        self.reason = str(rows[0]["cancel_reason"] or "")
        return True


class SyncForcedStop(RuntimeError):  # noqa: N818 - named for the event
    def __init__(self, watch: CancelWatch) -> None:
        self.watch = watch
        super().__init__(
            f"cancelled by {watch.requested_by}; the sync worker did not stop within "
            f"{watch.grace_s:.0f}s and was ended"
        )


def record_forced_stop(
    state: Any,
    watch: CancelWatch,
    *,
    mode: str,
    started_at: str | None = None,
    dirty_scope: str | None = None,
) -> dict[str, Any]:
    now = _now()
    outcome = {
        "requested_by": watch.requested_by or "a caller",
        "reason": watch.reason or None,
        "forced": True,
        "grace_seconds": watch.grace_s,
        "last_phase": watch.last_phase,
    }

    def attempt(what: str, step: Callable[[], Any]) -> None:
        try:
            step()
        except Exception:  # noqa: BLE001 - see the docstring
            logger.warning(
                "after ending the sync of %s, could not %s", watch.source_id, what, exc_info=True
            )

    if watch.find_owner():
        attempt(
            "expire its run",
            lambda: state.execute(
                "UPDATE sync_runs SET heartbeat_at=? WHERE source_id=? AND owner=?",
                (EXPIRED_HEARTBEAT, watch.source_id, watch.owner),
            ),
        )
        attempt(
            "release its source lease",
            lambda: state.execute(
                "DELETE FROM source_leases WHERE source_id=? AND owner=?",
                (watch.source_id, watch.owner),
            ),
        )
    if dirty_scope:
        attempt(
            "mark enrichment owed",
            lambda: state.set_fingerprint(dirty_scope.format(name=watch.source_id), "1", now),
        )
    attempt(
        "close its request",
        lambda: requests.close(
            state, watch.request_id, requests.CANCELLED, outcome="ended after its grace period"
        ),
    )
    attempt("mark it cancelled", lambda: state.mark_source_status(watch.source_id, "cancelled"))
    attempt(
        "record the event",
        lambda: state.append_sync_event(
            state.new_sync_event_id(),
            watch.source_id,
            "sync.cancelled",
            "cancelled",
            started_at or now,
            now,
            {"mode": mode, "cancelled": outcome},
        ),
    )
    logger.warning(
        "Ended the sync worker of %s: cancelled by %s and still running after %.0fs (%s)",
        watch.source_id,
        outcome["requested_by"],
        watch.grace_s,
        watch.last_phase or "no phase reported",
    )
    return outcome


def heal_vectors(engine: Any, source_name: str, report: Any = None) -> int:
    if engine.vectors is None or source_name in pack_tables.own_index_sources(engine.state):
        return 0
    from pheasant.sync import meaning

    embedded = 0
    aside = meaning.later(engine)
    try:
        rows = engine.state.rows(
            "SELECT id, artifact_id FROM chunks WHERE source_id=?", (source_name,)
        )
        held = engine.vectors.store.existing_ids([str(row["id"]) for row in rows])
        lacking = sorted({str(row["artifact_id"]) for row in rows if str(row["id"]) not in held})
        total = sum(1 for row in rows if str(row["id"]) not in held)
        done = itertools.count(1)

        def progress(count: int) -> None:
            finished = max(next(done) for _ in range(max(1, count)))
            if report is not None:
                report("embedding", min(finished, total), total, "finishing an interrupted sync")

        for artifact_id in lacking:
            chunks = engine.state.rows(
                "SELECT id, text, text_hash FROM chunks WHERE artifact_id=? ORDER BY chunk_index",
                (artifact_id,),
            )
            embedded += engine.vectors.index_artifact(
                source_name, artifact_id, [dict(chunk) for chunk in chunks], progress, later=aside
            )
        if aside:
            meaning.owe(engine, source_name, embedded)
            return 0
        if lacking:
            engine.vectors.flush(on_progress=progress, source_id=source_name)
        if embedded:
            logger.warning(
                "%s: embedded %d chunk(s) an interrupted sync committed without vectors",
                source_name,
                embedded,
            )
    except Exception:  # noqa: BLE001 - a repair must not fail the sync it precedes
        logger.warning("could not heal the vectors of %s", source_name, exc_info=True)
    return embedded
