from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pheasant.sync.supervision import SyncForcedStop
from pheasant.telemetry.sync_trace import CHILD_ENV, SyncTrace
from pheasant.telemetry.sync_trace import emit as emit_spans

logger = logging.getLogger(__name__)


PROGRESS_MARKER = "pheasant.progress"

DEFAULT_TIMEOUT_S = 6 * 60 * 60
DEFAULT_INACTIVITY_TIMEOUT_S = 30 * 60
DEFAULT_LEASE_WAIT_S = DEFAULT_TIMEOUT_S - 60


class SyncWorkerStalled(RuntimeError): ...


def end_child(process: subprocess.Popen, *, grace_s: float = 5.0) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
        )
    try:
        process.terminate()
        process.wait(timeout=grace_s)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=grace_s)
    except OSError:
        pass


def run_sync(
    config_path: str | Path,
    source_name: str | None = None,
    mode: str = "incremental",
    *,
    timeout: float = DEFAULT_TIMEOUT_S,
    full_scan: bool = False,
    depth: int | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    task_payload: dict[str, Any] | None = None,
    cancel_watch: Any = None,
) -> dict[str, Any]:
    if cancel_watch is not None and on_progress is None:

        def on_progress(_event: dict[str, Any]) -> None:
            return None

    command = [
        sys.executable,
        "-m",
        "pheasant",
        "sync",
        "--config",
        str(config_path),
        "--mode",
        mode,
        "--json",
        "--worker-child",
    ]
    if source_name:
        command += ["--source", source_name]
    else:
        command += ["--all"]
    if full_scan:
        command += ["--full-scan"]
    if depth is not None:
        command += ["--depth", str(depth)]
    if on_progress is not None:
        command += ["--progress"]
    payload_file: str | None = None
    if task_payload:
        import tempfile

        fd, payload_file = tempfile.mkstemp(prefix="pheasant-task-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(task_payload, handle, sort_keys=True, separators=(",", ":"))
        command += ["--task-payload-file", payload_file]
    command += ["--wait-for-lease", str(DEFAULT_LEASE_WAIT_S)]

    logger.info("Starting sync worker: %s", " ".join(command[3:]))
    failed_run = SyncTrace(source_name or "all", mode)
    try:
        returncode, stdout, stderr = _run_streaming(command, timeout, on_progress, cancel_watch)
    except SyncForcedStop as exc:
        return {
            "status": "cancelled",
            "forced": True,
            "source_id": source_name,
            "error": str(exc),
            "results": [],
        }
    except SyncWorkerStalled as exc:
        logger.error("Sync worker stalled: %s", exc)
        return {
            "status": "timeout",
            "source_id": source_name,
            "error": str(exc),
            "results": [],
        }
    except subprocess.TimeoutExpired:
        logger.error("Sync worker timed out after %.0fs", timeout)
        return {"status": "timeout", "source_id": source_name, "results": []}
    finally:
        if payload_file is not None:
            Path(payload_file).unlink(missing_ok=True)

    if returncode != 0:
        tail = (stderr or "").strip().splitlines()[-5:]
        error = "\n".join(tail)
        if returncode < 0:
            error = "\n".join([killed_by(-returncode), *(["last output:", *tail] if tail else [])])
        logger.error("Sync worker failed (exit %s): %s", returncode, " / ".join(error.splitlines()))
        emit_spans(failed_run.finish("failed", {"exit_code": returncode}, error=error[:500]))
        return {
            "status": "failed",
            "source_id": source_name,
            "error": error,
            "results": [],
        }

    _forward_child_log(stderr)
    return _parse_report(stdout, source_name)


def killed_by(signum: int) -> str:
    import signal

    try:
        name = signal.Signals(signum).name
    except ValueError:
        name = f"signal {signum}"
    if signum == 9:
        return (
            "the sync worker was killed (SIGKILL); in a container that is almost always "
            "the memory limit. Nothing it read after its last commit was recorded: raise "
            "the indexer's memory or split the source"
        )
    return f"the sync worker was killed by {name}"


FORWARDED_LOG_LINES = 200


def _forward_child_log(stderr: str | None) -> None:
    lines = [line for line in (stderr or "").splitlines() if line.strip()]
    for line in lines[:FORWARDED_LOG_LINES]:
        logger.warning("sync worker: %s", line)
    if len(lines) > FORWARDED_LOG_LINES:
        logger.warning(
            "sync worker: %d more line(s) not repeated", len(lines) - FORWARDED_LOG_LINES
        )


def _run_streaming(
    command: list[str],
    timeout: float,
    on_progress: Callable[[dict[str, Any]], None] | None,
    cancel_watch: Any = None,
) -> tuple[int, str, str]:
    from pheasant.sync import provenance

    env = {
        **os.environ,
        CHILD_ENV: "1",
        **(cancel_watch.child_env() if cancel_watch else {}),
        **provenance.child_env(),
    }
    if on_progress is None:
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, check=False, env=env
        )
        return completed.returncode, completed.stdout, completed.stderr

    with subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        env=env,
    ) as process:
        assert process.stdout is not None
        assert process.stderr is not None
        return _monitor_streaming_process(
            process,
            command,
            timeout,
            on_progress,
            PROGRESS_MARKER,
            cancel_watch,
        )


def _monitor_streaming_process(
    process: subprocess.Popen,
    command: list[str],
    timeout: float,
    on_progress: Callable[[dict[str, Any]], None],
    progress_marker: str,
    cancel_watch: Any = None,
) -> tuple[int, str, str]:
    import json as _json

    assert process.stdout is not None
    assert process.stderr is not None
    events: queue.Queue[tuple[str, str | None]] = queue.Queue()

    def read_stream(name: str, stream) -> None:  # type: ignore[no-untyped-def]
        try:
            for raw in stream:
                events.put((name, raw.rstrip("\n")))
        finally:
            events.put((name, None))

    readers = [
        threading.Thread(
            target=read_stream,
            args=("stdout", process.stdout),
            name="pheasant-sync-stdout",
            daemon=True,
        ),
        threading.Thread(
            target=read_stream,
            args=("stderr", process.stderr),
            name="pheasant-sync-stderr",
            daemon=True,
        ),
    ]
    for reader in readers:
        reader.start()

    collected: list[str] = []
    errors: list[str] = []
    started = time.monotonic()
    deadline = started + max(0.0, float(timeout))
    last_progress = started
    stall_budget = max(0.01, float(DEFAULT_INACTIVITY_TIMEOUT_S))
    ended: set[str] = set()

    while len(ended) < 2:
        now = time.monotonic()
        if now >= deadline:
            process.kill()
            process.wait(timeout=5)
            raise subprocess.TimeoutExpired(command, timeout)
        if cancel_watch is not None and cancel_watch.overdue():
            end_child(process)
            raise SyncForcedStop(cancel_watch)
        silent_for = now - last_progress
        if silent_for >= stall_budget:
            process.kill()
            process.wait(timeout=5)
            raise SyncWorkerStalled(
                f"no progress for {stall_budget:.0f}s; child was terminated so its "
                "queue task can be retried"
            )
        wait_for = min(0.5, deadline - now, stall_budget - silent_for)
        try:
            stream_name, line = events.get(timeout=max(0.01, wait_for))
        except queue.Empty:
            continue
        if line is None:
            ended.add(stream_name)
            continue
        if stream_name == "stderr":
            errors.append(line)
            continue

        last_progress = time.monotonic()
        if not line:
            continue
        payload = None
        if line.startswith("{"):
            try:
                payload = _json.loads(line)
            except _json.JSONDecodeError:
                payload = None
        if isinstance(payload, dict) and payload.get("marker") == progress_marker:
            if cancel_watch is not None:
                cancel_watch.note_phase(payload.get("phase"))
            try:
                on_progress(payload)
            except Exception:  # pragma: no cover - never fail a sync for this
                logger.debug("progress forwarding failed", exc_info=True)
            continue
        collected.append(line)

    try:
        process.wait(timeout=max(0.01, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
        raise
    for reader in readers:
        reader.join(timeout=1)
    return process.returncode, "\n".join(collected), "\n".join(errors)


class WorkerBackedEngine:
    def __init__(self, engine: Any, config_path: str | Path) -> None:
        object.__setattr__(self, "_engine", engine)
        object.__setattr__(self, "_config_path", str(config_path))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._engine, name)

    def _cancel_watch(self, source_name: str, request_id: str | None = None) -> Any:
        from pheasant.sync.supervision import DEFAULT_CANCEL_GRACE_SECONDS, CancelWatch

        config = getattr(self._engine, "config", None)
        concurrency = getattr(getattr(config, "sync", None), "concurrency", None)
        grace = getattr(concurrency, "cancel_grace_seconds", DEFAULT_CANCEL_GRACE_SECONDS)
        return CancelWatch(
            getattr(self._engine, "state", None),
            source_name,
            request_id,
            grace_s=float(DEFAULT_CANCEL_GRACE_SECONDS if grace is None else grace),
        )

    def _forced(self, watch: Any, report: dict[str, Any], mode: str, started_at: str) -> Any:
        from pheasant.sync.engine import SyncEngine, SyncResult
        from pheasant.sync.supervision import record_forced_stop

        outcome = record_forced_stop(
            self._engine.state,
            watch,
            mode=mode,
            started_at=started_at,
            dirty_scope=SyncEngine._ENRICH_DIRTY_SCOPE,
        )
        try:
            self._engine.reload_graph()
        except Exception as exc:  # pragma: no cover - reload is best effort
            logger.warning("Could not reload the graph after ending a sync worker: %s", exc)
        return SyncResult(
            source_id=watch.source_id,
            indexed_artifacts=0,
            skipped_artifacts=0,
            graph_nodes=0,
            graph_edges=0,
            status="cancelled",
            details={"cancelled": outcome, "error": report.get("error")},
        )

    def _run(self, *args: Any, **kwargs: Any) -> dict:
        config = getattr(self._engine, "config", None)
        if config is not None and config.sync.queue.enabled:
            from pheasant.sync.lanes import lane_count
            from pheasant.sync.writer import run

            return run(*args, slots=lane_count(config), **kwargs)
        return run_sync(*args, **kwargs)

    def keep_writer(self, owner: str, *, start: bool = True) -> None:
        if self._can_delegate():
            from pheasant.sync import writer
            from pheasant.sync.lanes import lane_count

            writer.tend(self._config_path, lane_count(self._engine.config), owner, start=start)

    def _can_delegate(self) -> bool:
        cached = getattr(self, "_delegate", None)
        if cached is not None:
            return cached

        decision = False
        try:
            path = Path(self._config_path)
            if path.is_file():
                from pheasant.config.loader import load_config
                from pheasant.persistence.paths import StatePaths

                on_disk = StatePaths.from_config(load_config(path)).state
                decision = Path(on_disk).resolve() == Path(self._engine.paths.state).resolve()
                if not decision:
                    logger.info(
                        "Config at %s describes a different state directory; "
                        "indexing in-process instead of in a worker",
                        path,
                    )
        except Exception as exc:  # pragma: no cover - unreadable config
            logger.debug("Cannot delegate indexing to a worker (%s)", exc)
            decision = False

        object.__setattr__(self, "_delegate", decision)
        return decision

    def sync_source(
        self,
        source_name: str,
        mode: str = "incremental",
        *,
        max_depth: int | None = None,
        full_scan: bool = False,
        on_progress: Any = None,
    ) -> Any:
        if not self._can_delegate():
            return self._engine.sync_source(
                source_name,
                mode,
                max_depth=max_depth,
                full_scan=full_scan,
                on_progress=_as_engine_hook(on_progress),
            )
        from pheasant.ingestion.pipeline import utc_now

        watch = self._cancel_watch(source_name)
        started_at = utc_now()
        report = self._run(
            self._config_path,
            source_name,
            mode,
            depth=max_depth,
            full_scan=full_scan,
            on_progress=on_progress,
            cancel_watch=watch,
        )
        if report.get("forced"):
            return self._forced(watch, report, mode, started_at)
        results = self._adopt(report)
        return results[0] if results else self._empty(source_name, report)

    def apply_index_task(self, task: Any, *, on_progress: Any = None) -> Any:
        if not self._can_delegate():
            return self._engine.apply_index_task(
                task,
                on_progress=_as_engine_hook(on_progress),
            )
        from pheasant.ingestion.pipeline import utc_now
        from pheasant.sync import request_ledger

        watch = (
            self._cancel_watch(str(task.source_id), request_ledger.request_id_of(task))
            if request_ledger.tracked(task)
            else None
        )
        started_at = utc_now()
        report = self._run(
            self._config_path,
            str(task.source_id),
            str(task.mode),
            full_scan=task.full_scan,
            depth=task.max_depth,
            on_progress=on_progress,
            task_payload={
                **dict(task.payload or {}),
                "_delivery_attempt": int(getattr(task, "attempts", 0) or 0),
                "_task_id": str(getattr(task, "id", "") or ""),
            },
            cancel_watch=watch,
        )
        if report.get("forced") and watch is not None:
            return self._forced(watch, report, str(task.mode), started_at)
        results = self._adopt(report)
        return results[0] if results else self._empty(str(task.source_id), report)

    def sync_all(
        self,
        mode: str = "incremental",
        *,
        max_depth: int | None = None,
        full_scan: bool = False,
        on_progress: Any = None,
        scheduled: bool = False,
    ) -> list[Any]:
        if not self._can_delegate():
            return self._engine.sync_all(
                mode,
                max_depth=max_depth,
                full_scan=full_scan,
                on_progress=_as_engine_hook(on_progress),
                scheduled=scheduled,
            )
        from pheasant.sync.lanes import lanes_enabled, publish_sources

        if lanes_enabled(getattr(self._engine, "config", None)):
            return publish_sources(
                self._engine, mode, max_depth=max_depth, full_scan=full_scan, scheduled=scheduled
            )
        if scheduled:
            from pheasant.sync.pipeline import beat_sources, default_interval

            enabled = self._engine.enabled_sources()
            state = getattr(self._engine, "state", None)
            default = default_interval(getattr(self._engine, "config", None), state)
            names = [s.name for s in beat_sources(enabled, state, default_interval=default)]
            if names != [s.name for s in enabled]:
                return [
                    self.sync_source(name, mode, max_depth=max_depth, on_progress=on_progress)
                    for name in names
                ]
        report = self._run(
            self._config_path,
            None,
            mode,
            depth=max_depth,
            full_scan=full_scan,
            on_progress=on_progress,
        )
        results = self._adopt(report)
        if not results and report.get("status") != "ok":
            return [self._empty(None, report)]
        return results

    def startup(self, on_progress: Any = None) -> list[Any]:
        engine = self._engine
        engine.paths.ensure()
        engine.state.migrate()
        engine.reconcile_embeddings()
        from pheasant.sync.pipeline import startup_sources

        enabled = engine.enabled_sources()
        names = startup_sources(enabled, getattr(engine, "config", None))
        from pheasant.sync.lanes import lanes_enabled, publish_sources

        if names and self._can_delegate() and lanes_enabled(getattr(engine, "config", None)):
            return publish_sources(engine, "incremental", names=names)
        if names and len(names) == len(enabled) and self._can_delegate():
            return self.sync_all("incremental", on_progress=on_progress)
        results = []
        for name in names:
            results.append(self.sync_source(name, "incremental", on_progress=on_progress))
        return results

    def _adopt(self, report: dict[str, Any]) -> list[Any]:
        from pheasant.sync.engine import SyncResult

        for item in report.get("results") or []:
            emit_spans((item.get("details") or {}).pop("otel_spans", None) or [])
        results = [
            SyncResult(
                source_id=str(item.get("source_id") or ""),
                indexed_artifacts=int(item.get("indexed_artifacts") or 0),
                skipped_artifacts=int(item.get("skipped_artifacts") or 0),
                graph_nodes=int(item.get("graph_nodes") or 0),
                graph_edges=int(item.get("graph_edges") or 0),
                status=str(item.get("status") or "unknown"),
                details=item.get("details") or {},
            )
            for item in report.get("results") or []
        ]
        if any(r.indexed_artifacts for r in results) or report.get("status") == "ok":
            try:
                self._engine.reload_graph()
            except Exception as exc:  # pragma: no cover - reload is best effort
                logger.warning("Could not reload the graph after a worker sync: %s", exc)
        return results

    @staticmethod
    def _empty(source_name: str | None, report: dict[str, Any]) -> Any:
        from pheasant.sync.engine import SyncResult

        return SyncResult(
            source_id=source_name or "",
            indexed_artifacts=0,
            skipped_artifacts=0,
            graph_nodes=0,
            graph_edges=0,
            status=str(report.get("status") or "unknown"),
            details={"error": report.get("error")} if report.get("error") else {},
        )


def _as_engine_hook(on_progress: Callable[[dict[str, Any]], None] | None):
    if on_progress is None:
        return None

    def hook(
        phase: str, current: int, total: int | None, detail: str, meta: dict | None = None
    ) -> None:
        on_progress(
            {"phase": phase, "current": current, "total": total, "detail": detail, "meta": meta}
        )

    return hook


def _parse_report(stdout: str, source_name: str | None) -> dict[str, Any]:
    for line in reversed((stdout or "").strip().splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and "results" in payload:
            return payload
    return {"status": "unknown", "source_id": source_name, "results": []}
