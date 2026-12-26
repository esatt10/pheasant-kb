from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from queue import Empty, Queue
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from pheasant.ingestion.pipeline import utc_now
from pheasant.job_snapshots import (
    SNAPSHOT_HEARTBEAT_SECONDS,
    STALL_AFTER_SECONDS,
)
from pheasant.persistence import job_scope, workspace_scope
from pheasant.telemetry.interactions import current_modality, inject_traceparent

TERMINAL = frozenset({"succeeded", "failed", "cancelled"})

DEFAULT_MAX_RECORDS = 200

LOG_TAIL = 40

FAILURE_TAIL = 25

RATE_SAMPLES = 30


logger = logging.getLogger(__name__)


JOBS_CLEAR_PATH = "/internal/jobs/clear"


class JobClearServiceError(RuntimeError): ...


class JobClearServiceClient:
    def __init__(
        self,
        base_url: str,
        token_env: str,
        *,
        timeout_seconds: float = 10.0,
        identity: Any = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token_env = token_env
        self.identity = identity
        self.timeout = max(0.1, float(timeout_seconds))
        self._opener = build_opener(ProxyHandler({}))

    def clear(self, job_id: str | None = None) -> int:
        from pheasant.security.service_auth import outbound_token

        token = outbound_token(self.token_env, self.identity)
        if not token:
            raise JobClearServiceError(
                f"The job service requires a token in environment variable {self.token_env!r}"
            )
        query = f"?{urlencode({'job_id': job_id})}" if job_id else ""
        request = Request(
            f"{self.base_url}{JOBS_CLEAR_PATH}{query}",
            method="DELETE",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
        )
        inject_traceparent(request.headers)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            try:
                detail = json.loads(exc.read().decode("utf-8")).get("detail")
            except Exception:  # pragma: no cover - a malformed upstream response
                detail = None
            raise JobClearServiceError(detail or exc.reason) from exc
        except (OSError, TimeoutError, URLError, json.JSONDecodeError) as exc:
            raise JobClearServiceError(
                f"job service at {self.base_url!r} could not clear finished jobs: {exc}"
            ) from exc
        try:
            return int(payload["cleared"])
        except (KeyError, TypeError, ValueError) as exc:
            raise JobClearServiceError("job service returned an invalid response") from exc


def _fraction(current: int, total: int | None) -> float | None:
    if not total:
        return None
    return min(1.0, current / total)


@dataclass
class SourceProgress:
    source: str
    phase: str = "queued"
    current: int = 0
    total: int | None = None
    detail: str = ""
    status: str = "running"
    indexed: int = 0
    skipped: int = 0
    failed: int = 0
    bytes_done: int = 0
    started_at: str = field(default_factory=utc_now)
    last_progress_at: str = field(default_factory=utc_now)
    finished_at: str | None = None
    phase_seconds: dict[str, float] = field(default_factory=dict)
    failures: deque[dict[str, str]] = field(default_factory=lambda: deque(maxlen=FAILURE_TAIL))

    _samples: deque[tuple[float, int]] = field(
        default_factory=lambda: deque(maxlen=RATE_SAMPLES), repr=False
    )
    _phase_started: float = field(default_factory=time.monotonic, repr=False)
    _last_monotonic: float = field(default_factory=time.monotonic, repr=False)

    def observe(
        self,
        *,
        phase: str | None,
        current: int | None,
        total: int | None,
        detail: str | None,
        stats: dict[str, Any] | None,
        now: float,
    ) -> None:
        if phase is not None and phase != self.phase:
            self.phase_seconds[self.phase] = self.phase_seconds.get(self.phase, 0.0) + (
                now - self._phase_started
            )
            self._phase_started = now
            self.phase = phase
            if total is None:
                self.total = None
            self._samples.clear()
        if total is not None:
            self.total = total
        if current is not None:
            self.current = current
            self._samples.append((now, current))
        if detail is not None:
            self.detail = detail
        for key in ("indexed", "skipped", "failed", "bytes_done"):
            value = (stats or {}).get(key)
            if value is not None:
                setattr(self, key, int(value))
        for failure in (stats or {}).get("failures") or []:
            if isinstance(failure, dict):
                self.failures.append(
                    {"path": str(failure.get("path", "")), "error": str(failure.get("error", ""))}
                )
        self.last_progress_at = utc_now()
        self._last_monotonic = now

    def finish(self, status: str, now: float) -> None:
        self.phase_seconds[self.phase] = self.phase_seconds.get(self.phase, 0.0) + (
            now - self._phase_started
        )
        self._phase_started = now
        self.status = status
        self.finished_at = utc_now()
        if self.total and status == "succeeded":
            self.current = self.total

    @property
    def active(self) -> bool:
        return self.status not in TERMINAL

    def files_per_second(self, now: float) -> float | None:
        if len(self._samples) < 2:
            return None
        (first_at, first_count), (last_at, last_count) = self._samples[0], self._samples[-1]
        elapsed = last_at - first_at
        advanced = last_count - first_count
        if elapsed <= 0 or advanced <= 0:
            return None
        return advanced / elapsed

    def eta_seconds(self, now: float) -> float | None:
        rate = self.files_per_second(now)
        if not rate or not self.total:
            return None
        remaining = max(0, self.total - self.current)
        return remaining / rate

    def seconds_since_progress(self, now: float) -> float:
        return max(0.0, now - self._last_monotonic)

    def stalled(self, now: float) -> bool:
        return self.active and self.seconds_since_progress(now) > STALL_AFTER_SECONDS

    def as_dict(self, now: float | None = None) -> dict[str, Any]:
        now = time.monotonic() if now is None else now
        elapsed_phase = self.phase_seconds.get(self.phase, 0.0)
        if self.active:
            elapsed_phase += now - self._phase_started
        return {
            "source": self.source,
            "phase": self.phase,
            "current": self.current,
            "total": self.total,
            "detail": self.detail,
            "status": self.status,
            "active": self.active,
            "fraction": _fraction(self.current, self.total),
            "indexed": self.indexed,
            "skipped": self.skipped,
            "failed": self.failed,
            "bytes_done": self.bytes_done,
            "files_per_second": self.files_per_second(now),
            "eta_seconds": self.eta_seconds(now),
            "seconds_since_progress": self.seconds_since_progress(now),
            "stalled": self.stalled(now),
            "started_at": self.started_at,
            "last_progress_at": self.last_progress_at,
            "finished_at": self.finished_at,
            "phase_seconds": {
                **self.phase_seconds,
                **({self.phase: elapsed_phase} if self.active else {}),
            },
            "failures": list(self.failures),
        }


@dataclass
class JobProgress:
    phase: str = "starting"
    current: int = 0
    total: int | None = None
    detail: str = ""

    @property
    def fraction(self) -> float | None:
        return _fraction(self.current, self.total)


@dataclass
class Job:
    id: str
    kind: str
    label: str
    targets: list[str] = field(default_factory=list)
    status: str = "queued"
    progress: JobProgress = field(default_factory=JobProgress)
    started_at: str = ""
    finished_at: str | None = None
    error: str | None = None
    result: dict[str, Any] | None = None
    log: deque[str] = field(default_factory=lambda: deque(maxlen=LOG_TAIL))
    sources: dict[str, SourceProgress] = field(default_factory=dict)
    origin: str | None = None
    workspace_id: str | None = None
    initiator: str | None = None

    def source_record(self, name: str) -> SourceProgress:
        record = self.sources.get(name)
        if record is None:
            record = SourceProgress(source=name)
            self.sources[name] = record
        return record

    def recompute(self, now: float) -> None:
        records = list(self.sources.values())
        if not records:
            return
        active = [r for r in records if r.active] or records
        self.progress.current = sum(r.current for r in records)
        totals = [r.total for r in records]
        self.progress.total = sum(t for t in totals if t) if all(t for t in totals) else None
        newest = max(active, key=lambda r: r._last_monotonic)
        self.progress.phase = newest.phase
        self.progress.detail = (
            f"[{newest.source}] {newest.detail}" if len(records) > 1 else newest.detail
        )

    def as_dict(self, now: float | None = None) -> dict[str, Any]:
        now = time.monotonic() if now is None else now
        payload = asdict(
            self,
            dict_factory=lambda items: {k: v for k, v in items if k not in {"log", "sources"}},
        )
        payload["log"] = list(self.log)
        payload["progress"]["fraction"] = self.progress.fraction
        payload["active"] = self.status not in TERMINAL
        payload["sources"] = [
            record.as_dict(now) for record in sorted(self.sources.values(), key=lambda r: r.source)
        ]
        payload["stalled"] = any(record.stalled(now) for record in self.sources.values())
        payload["failed_files"] = sum(record.failed for record in self.sources.values())
        return payload


class JobRegistry:
    def __init__(
        self,
        max_records: int = DEFAULT_MAX_RECORDS,
        *,
        shared_path: str | Path | None = None,
        async_snapshots: bool = False,
        state: Any = None,
        kb_id: str = "",
        retention_days: int = 30,
    ) -> None:
        self._state = state
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._max_records = max_records
        self._subscribers: list[Queue] = []
        from pheasant.job_publication import configure
        from pheasant.persistence.durable_jobs import store_for

        configure(
            self,
            store_for(state, kb_id, retention_days, shared_path, max_records),
            async_snapshots,
            SNAPSHOT_HEARTBEAT_SECONDS,
            TERMINAL,
        )

    def close(self) -> None:
        self._closed.set()
        if self._heartbeat is not None and self._heartbeat is not threading.current_thread():
            self._heartbeat.join(timeout=2.0)
        if self._publisher is not None:
            self._publisher.close()

    def create(
        self,
        kind: str,
        label: str,
        targets: list[str] | None = None,
        *,
        job_id: str | None = None,
        origin: str | None = None,
    ) -> Job:
        targets = list(targets or [])
        job = Job(
            id=job_id or uuid.uuid4().hex[:12],
            kind=kind,
            label=label,
            targets=targets,
            status="running",
            started_at=utc_now(),
            origin=origin or current_modality(),
            workspace_id=job_scope.owner_of(targets, self._state),
            initiator=workspace_scope.accountable_principal(),
        )
        for target in targets:
            job.source_record(target)
        with self._lock:
            self._jobs[job.id] = job
            self._order.append(job.id)
            self._evict()
        self._publish(job)
        return job

    def progress(
        self,
        job_id: str,
        *,
        phase: str | None = None,
        current: int | None = None,
        total: int | None = None,
        detail: str | None = None,
        source: str | None = None,
        stats: dict[str, Any] | None = None,
    ) -> None:
        now = time.monotonic()
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status in TERMINAL:
                return
            name = source
            if name is None:
                names = list(job.sources)
                name = names[0] if len(names) == 1 else "*"
            elif name != "*":
                job.sources.pop("*", None)
            record = job.source_record(name)
            record.observe(
                phase=phase,
                current=current,
                total=total,
                detail=detail,
                stats=stats,
                now=now,
            )
            if detail is not None:
                prefix = f"[{name}] " if name != "*" and len(job.sources) > 1 else ""
                job.log.append(f"{utc_now()} {prefix}{detail}")
            job.recompute(now)
            snapshot = job
        self._publish(snapshot)

    def finish(
        self,
        job_id: str,
        status: str = "succeeded",
        *,
        error: str | None = None,
        result: dict[str, Any] | None = None,
    ) -> None:
        now = time.monotonic()
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.status = status
            job.error = error
            job.result = result
            job.finished_at = utc_now()
            for record in job.sources.values():
                if record.active:
                    record.finish(status, now)
            job.progress.phase = status
            job.recompute(now)
            if job.progress.total and status == "succeeded":
                job.progress.current = job.progress.total
            snapshot = job
        self._publish(snapshot)

    def finish_source(self, job_id: str, source: str, status: str = "succeeded") -> None:
        now = time.monotonic()
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status in TERMINAL:
                return
            record = job.sources.get(source)
            if record is None or not record.active:
                return
            record.finish(status, now)
            job.recompute(now)
            snapshot = job
        self._publish(snapshot)

    def get(self, job_id: str) -> dict[str, Any] | None:
        from pheasant.job_publication import lookup

        found = lookup(self, job_id)
        return found if job_scope.readable(found) else None

    def list(self, *, active_only: bool = False, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            local = {
                job_id: self._jobs[job_id].as_dict()
                for job_id in self._order
                if job_id in self._jobs
            }
        local = {key: row for key, row in local.items() if job_scope.readable(row)}
        from pheasant.job_publication import merge_visible, shared_listing

        shared = shared_listing(self._shared, limit)
        merged = merge_visible(self._shared, local, shared)
        records = [record for record in merged.values() if job_scope.readable(record)]
        if active_only:
            records = [record for record in records if bool(record.get("active"))]
        active = sorted(
            (record for record in records if bool(record.get("active"))),
            key=lambda record: str(record.get("started_at") or ""),
            reverse=True,
        )
        done = sorted(
            (record for record in records if not bool(record.get("active"))),
            key=lambda record: str(record.get("finished_at") or record.get("started_at") or ""),
            reverse=True,
        )
        return (active + done)[:limit]

    def active_for(self, target: str) -> Job | None:
        with self._lock:
            for job_id in reversed(self._order):
                job = self._jobs.get(job_id)
                if job and job.status not in TERMINAL and target in job.targets:
                    return job
        return None

    def last_outcome_for(self, target: str) -> Job | None:
        with self._lock:
            for job_id in reversed(self._order):
                job = self._jobs.get(job_id)
                if job and job.status in TERMINAL and target in job.targets:
                    return job
        return None

    def snapshot(self) -> list[dict[str, Any]]:
        return self.list(limit=self._max_records)

    def active_snapshot_for(self, target: str, records: list | None = None) -> dict | None:
        records = self.snapshot() if records is None else records
        return next(
            (r for r in records if r.get("active") and target in (r.get("targets") or [])), None
        )

    def last_outcome_snapshot_for(self, target: str, records: list | None = None) -> dict | None:
        records = self.snapshot() if records is None else records
        return next(
            (r for r in records if not r.get("active") and target in (r.get("targets") or [])),
            None,
        )

    def source_progress(self, target: str, records: list | None = None) -> dict[str, Any] | None:
        now = time.monotonic()
        with self._lock:
            for job_id in reversed(self._order):
                job = self._jobs.get(job_id)
                if job is None or job.status in TERMINAL:
                    continue
                record = job.sources.get(target)
                if record is not None:
                    return record.as_dict(now)
        active = self.active_snapshot_for(target, records)
        if active is None:
            return None
        return next(
            (
                record
                for record in (active.get("sources") or [])
                if record.get("source") == target and record.get("active")
            ),
            None,
        )

    def metrics_sample(self) -> dict[str, Any]:
        ratio: dict[str, float] = {}
        rate: dict[str, float] = {}
        eta: dict[str, float] = {}
        stalled: dict[str, float] = {}
        preparation_backlog = 0
        queued = 0
        inflight = 0
        for job in self.list(active_only=True, limit=self._max_records):
            inflight += 1
            for record in job.get("sources") or []:
                if not record.get("active"):
                    continue
                queued += 1
                name = str(record.get("source") or "")
                fraction = record.get("fraction")
                if fraction is not None:
                    ratio[name] = float(fraction)
                observed = record.get("files_per_second")
                if observed is not None:
                    rate[name] = float(observed)
                remaining = record.get("eta_seconds")
                if remaining is not None:
                    eta[name] = float(remaining)
                stalled[name] = 1.0 if record.get("stalled") else 0.0
                if record.get("phase") == "preparing":
                    current = int(record.get("current") or 0)
                    total = record.get("total")
                    if total is not None:
                        preparation_backlog += max(0, int(total) - current)
        return {
            "pheasant_index_queue_depth": queued,
            "pheasant_index_inflight": inflight,
            "pheasant_index_progress_ratio": ratio,
            "pheasant_index_files_per_second": rate,
            "pheasant_index_eta_seconds": eta,
            "pheasant_index_stalled": stalled,
            "pheasant_index_preparation_backlog": preparation_backlog,
        }

    def clear(self, job_id: str | None = None) -> int:
        if job_id is None and job_scope.reader() is not None:
            mine = [row["id"] for row in self.list(limit=self._max_records) if not row["active"]]
            return sum(self.clear(str(identifier)) for identifier in mine)
        if job_id is not None and job_scope.reader() is not None and self.get(job_id) is None:
            return 0
        removed_ids: set[str] = set()
        with self._lock:
            selected = [job_id] if job_id is not None else list(self._order)
            for candidate in selected:
                job = self._jobs.get(candidate)
                if job is not None and job.status in TERMINAL:
                    self._jobs.pop(candidate, None)
                    removed_ids.add(candidate)
            if removed_ids:
                self._order = [candidate for candidate in self._order if candidate in self._jobs]
            if self._publisher is not None:
                self._publisher.discard(removed_ids)
        if self._shared is not None:
            removed_ids.update(self._shared.clear_finished(job_id))
        return len(removed_ids)

    def subscribe(self) -> Queue:
        queue: Queue = Queue(maxsize=256)
        with self._lock:
            self._subscribers.append(queue)
        return queue

    def unsubscribe(self, queue: Queue) -> None:
        with self._lock:
            if queue in self._subscribers:
                self._subscribers.remove(queue)

    def drain(self, queue: Queue) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        while True:
            try:
                items.append(queue.get_nowait())
            except Empty:
                return items

    def _publish(self, job: Job) -> None:
        with self._lock:
            if job.id not in self._jobs:
                return
            payload = job.as_dict()
            subscribers = list(self._subscribers)
            if self._publisher is not None:
                self._publisher.submit(payload)
        if self._shared is not None and self._publisher is None:
            try:
                self._shared.write(payload)
            except Exception:
                logger.debug("could not persist shared job snapshot", exc_info=True)
        for queue in subscribers:
            try:
                queue.put_nowait(payload)
            except Exception:
                pass

    def _evict(self) -> None:
        if len(self._order) <= self._max_records:
            return
        keep: list[str] = []
        removable = len(self._order) - self._max_records
        for job_id in self._order:
            job = self._jobs.get(job_id)
            if removable > 0 and job is not None and job.status in TERMINAL:
                self._jobs.pop(job_id, None)
                removable -= 1
                continue
            keep.append(job_id)
        self._order = keep
