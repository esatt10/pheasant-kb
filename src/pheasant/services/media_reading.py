from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

from pheasant.media import choices, vision
from pheasant.media import pictures as vectors
from pheasant.media.library import library
from pheasant.media.opening import Opener, from_config
from pheasant.media.reader import Job, Stopped, Tools, describe_trouble, measure_job, read_job
from pheasant.media.trouble import Later, Unreadable
from pheasant.persistence import media_tables as tables
from pheasant.persistence import workspace_scope
from pheasant.services import media_links
from pheasant.telemetry.spend import SpendLimitReached
from pheasant.telemetry.surface import Surface
from pheasant.telemetry.usage import channel

logger = logging.getLogger(__name__)

IDLE_SECONDS = 3.0
STALE_SECONDS = 120.0
BEAT_SECONDS = 15.0
RETRY_SECONDS = 300.0
SWEEP_SECONDS = 3600.0
LIMIT_WAIT_SECONDS = 3600.0
FLUSH_SECONDS = 5.0
READERS = 3
SIZE_SECONDS = 20.0


class Reading:
    def __init__(
        self,
        config: Any,
        state: Any,
        resync: Callable[[str, str], None],
        *,
        opener: Opener | None = None,
        idle_seconds: float = IDLE_SECONDS,
    ) -> None:
        self.config = config
        self.state = state
        self.resync = resync
        self.opener = opener
        self.idle_seconds = idle_seconds
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._ready: dict[str, float] = {}
        self._lock = threading.Lock()
        self._claiming = threading.Lock()
        self._swept = 0.0
        self._sized = 0.0

    def start(self) -> None:
        steps = [("measure", self.measure_once)]
        steps += [(f"read-{number}", self.read_once) for number in range(READERS)]
        for name, step in steps:
            thread = threading.Thread(
                target=self._loop, args=(step,), name=f"pheasant-media-{name}", daemon=True
            )
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=10.0)

    def _loop(self, step: Callable[[], bool]) -> None:
        while not self._stop.is_set():
            try:
                with (
                    workspace_scope.pool(),
                    workspace_scope.system(),
                    channel(Surface.INDEXING.value),
                ):
                    busy = step()
            except Exception:
                logger.warning("the media reader stumbled", exc_info=True)
                busy = False
            if not busy:
                self._stop.wait(self.idle_seconds)

    def _tools(self, row: dict[str, Any], owner: str) -> Tools:
        settings, _ = choices.for_source(self.config, self.state, row["source_id"])
        last = [time.monotonic()]

        def alive() -> None:
            if self._stop.is_set():
                raise Stopped
            if time.monotonic() - last[0] >= 2.0:
                last[0] = time.monotonic()
                if not tables.beat(self.state, row["artifact_id"], owner):
                    raise Stopped

        return Tools(
            self.config,
            self.state,
            self.opener or from_config(self.config),
            library(self.config),
            vision.from_config(self.config),
            vectors.embedder(self.config),
            alive,
            tables.source_choices(self.state, row["source_id"]),
            settings,
        )

    def _with_beat(self, row: dict[str, Any], owner: str, work: Callable[[], Any]) -> Any:
        done = threading.Event()

        def beating() -> None:
            with workspace_scope.pool(), workspace_scope.system():
                while not done.wait(BEAT_SECONDS):
                    try:
                        tables.beat(self.state, row["artifact_id"], owner)
                    except Exception:  # noqa: BLE001 - the next beat may land
                        logger.warning("a media job's heartbeat did not land", exc_info=True)

        thread = threading.Thread(target=beating, daemon=True)
        thread.start()
        try:
            return work()
        finally:
            done.set()

    def _attempt(
        self, row: dict[str, Any], owner: str, back: str, work: Callable[[Job], dict[str, Any]]
    ) -> dict[str, Any] | None:
        artifact = row["artifact_id"]
        try:
            job = Job(row, self._tools(row, owner))
            return self._with_beat(row, owner, lambda: work(job))
        except Stopped:
            tables.change(self.state, artifact, owner, state=back, owner=None)
        except Unreadable as exc:
            logger.warning("could not read %s: %s", row["relative_path"], exc.reason)
            tables.change(
                self.state,
                artifact,
                owner,
                state=tables.UNREADABLE,
                reason=exc.reason,
                code=exc.code,
                owner=None,
            )
        except Later as exc:
            tables.change(
                self.state,
                artifact,
                owner,
                state=back,
                reason=exc.reason,
                code=exc.code,
                next_try_at=tables.after(exc.seconds),
                down_since=row.get("down_since") or tables.now(),
                owner=None,
            )
        except SpendLimitReached as exc:
            tables.change(
                self.state,
                artifact,
                owner,
                state=back,
                reason=str(exc)[:500],
                code="spend_limit",
                next_try_at=tables.after(LIMIT_WAIT_SECONDS),
                owner=None,
            )
        except Exception as exc:  # noqa: BLE001 - one file never stops the others
            reason, code = describe_trouble(exc)
            tries = int(row["attempts"]) + 1
            logger.warning("reading %s failed: %s", row["relative_path"], reason, exc_info=True)
            tables.change(
                self.state,
                artifact,
                owner,
                state=tables.UNREADABLE if tries >= tables.MOST_ATTEMPTS else back,
                reason=reason,
                code=code,
                attempts=tries,
                next_try_at=tables.after(RETRY_SECONDS * tries),
                owner=None,
            )
        return None

    def measure_once(self) -> bool:
        owner = uuid.uuid4().hex
        row = tables.claim(self.state, owner, tables.MEASURING, tables.MEASURING, STALE_SECONDS)
        if row is None:
            self._sweep()
            return self._flush()
        found = self._attempt(row, owner, tables.MEASURING, measure_job)
        if found is not None:
            tables.change(
                self.state,
                row["artifact_id"],
                owner,
                state=tables.MEASURED,
                owner=None,
                reason=None,
                code=None,
                next_try_at=None,
                down_since=None,
                **found,
            )
        settings = choices.for_kb(self.config, self.state, row["kb_id"])
        tables.settle(self.state, row["kb_id"], round(settings.ask_above_dollars * 1e6))
        return True

    def read_once(self) -> bool:
        owner = uuid.uuid4().hex
        with self._claiming:
            row = tables.claim(self.state, owner, tables.WAITING, tables.READING, STALE_SECONDS)
        if row is None:
            return False
        if self._attempt(row, owner, tables.WAITING, read_job) is not None:
            tables.change(
                self.state,
                row["artifact_id"],
                owner,
                state=tables.READY,
                owner=None,
                reason=None,
                code=None,
                next_try_at=None,
                down_since=None,
            )
            with self._lock:
                self._ready.setdefault(row["source_id"], time.monotonic())
        return True

    def _flush(self) -> bool:
        now = time.monotonic()
        with self._lock:
            due = [s for s, at in self._ready.items() if now - at >= min(FLUSH_SECONDS, now)]
            for source in due:
                self._ready.pop(source)
        for source in due:
            try:
                self.resync(source, "incremental")
            except Exception:  # noqa: BLE001 - the next sync of the source applies it
                logger.warning("could not start the sync of %s", source, exc_info=True)
        return False

    def _sweep(self) -> None:
        now = time.monotonic()
        if now - self._sized >= SIZE_SECONDS:
            self._sized = now
            media_links.size_found(self.state)
        if self._swept and now - self._swept < SWEEP_SECONDS:
            return
        self._swept = now
        rows = self.state.rows(
            "SELECT source_id FROM media_jobs WHERE state=? GROUP BY source_id", (tables.READY,)
        )
        with self._lock:
            for row in rows:
                self._ready.setdefault(str(row["source_id"]), now)
        media_links.forget_lost(self.config, self.state)
        media_links.refresh_due(self.config, self.state, self.resync)


def start(app_state: Any, config: Any) -> Reading:
    from pheasant.services.upkeep_rules import resync_with

    services, engine = app_state.services, app_state.engine
    reading = Reading(config, services.state, resync_with(engine, services))
    reading.start()
    return reading
