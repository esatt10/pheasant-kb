"""Run a sync in a separate process, so indexing cannot starve serving.

Indexing is CPU-bound Python. In the server process that means the GIL: while
a sync runs, request threads barely get scheduled. Measured on a live index —
one model call took 0.57s idle and **107s** during a sync, and search latency
swung by 4x. Cooperative yielding (:mod:`pheasant.sync.pacing`) softened that;
it could not remove it, because the work and the serving still shared one
interpreter.

The server delegates indexing to a child interpreter. Fleets reuse the
supervised ``sync.writer`` process across tasks, retaining its graph working
set; standalone keeps the one-shot ``python -m pheasant sync`` path. Both
report progress and results while the parent keeps serving.

Nothing about correctness changes: the child takes the same per-source lease
(:class:`~pheasant.sync.locks.SourceLease`) the in-process path takes, so two
writers of one source still cannot overlap. ``SyncEngine.sync_source`` remains the
in-process path, used by the CLI, the tests, and anyone embedding pheasant.
"""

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


#: Progress lines carry this marker so the parent can tell them apart from the
#: final report (which is also JSON on stdout) without guessing at shape.
#:
#: Defined here rather than in `cli.py` because it is a protocol between two
#: processes and this is the side that *parses* it — the CLI emits it, and a
#: domain module importing the CLI to learn its own wire format is the
#: dependency running the wrong way.
PROGRESS_MARKER = "pheasant.progress"

#: A sync that has produced no output at all for this long is presumed hung.
DEFAULT_TIMEOUT_S = 6 * 60 * 60
DEFAULT_INACTIVITY_TIMEOUT_S = 30 * 60
# Leave a little time for the child to report a useful lease-timeout error
# before the parent subprocess timeout expires.
DEFAULT_LEASE_WAIT_S = DEFAULT_TIMEOUT_S - 60


class SyncWorkerStalled(RuntimeError):
    """A child stayed alive but emitted no progress for the stall budget."""


def end_child(process: subprocess.Popen, *, grace_s: float = 5.0) -> None:
    """End a sync child: asked first, then made to.

    ``terminate`` is SIGTERM on POSIX, which a Python child dies of at once
    unless it is inside a native call that holds the signal off; ``kill``
    covers that case. Either way nothing past the child's last commit was
    durable, which is what every caller of this already assumes.
    """

    if process.poll() is not None:
        return
    if os.name == "nt":
        # A virtual environment's `python.exe` is a launcher, and the
        # interpreter doing the sync is *its* child: end the whole tree.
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
        pass  # already gone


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
    """Index in a child process and return its report.

    The report mirrors :class:`~pheasant.sync.engine.SyncResult` fields when
    the child succeeds. A non-zero exit is reported, not raised: a failed sync
    must not take down the process that is still serving queries.

    With ``on_progress`` the child is run with ``--progress`` and its stdout is
    **streamed** rather than buffered, so the parent sees each NDJSON progress
    line as it is written. Without it, nothing changes: the child is not asked
    for progress and the output is simply collected.

    With ``cancel_watch`` (a :class:`~pheasant.sync.cancellation.CancelWatch`)
    the child is streamed too, and ended when it was cancelled and did not
    stop within the watch's grace period: the report is then ``cancelled``
    with ``forced: true``, and the caller records what the child could not.
    """

    if cancel_watch is not None and on_progress is None:
        # Watching needs the streamed path, and the streamed path's stall
        # budget needs progress lines: ask for them and discard them.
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
        # A file, not an argument: Linux refuses any single argument over
        # 128 KiB (MAX_ARG_STRLEN), and a task carrying a source's whole
        # configuration -- a 4,698-URL web collection's is ~330 KB -- failed
        # every sync with `[Errno 7] Argument list too long` before the child
        # started. Private to this user (mkstemp), removed once the child exits.
        import tempfile

        fd, payload_file = tempfile.mkstemp(prefix="pheasant-task-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(task_payload, handle, sort_keys=True, separators=(",", ":"))
        command += ["--task-payload-file", payload_file]
    # Server-owned workers queue behind another legitimate writer. The public
    # CLI remains fail-fast, which is important for scripts and diagnostics.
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
        # stderr carries the child's traceback; surface the tail, which is the
        # part that says what actually went wrong.
        tail = (stderr or "").strip().splitlines()[-5:]
        error = "\n".join(tail)
        if returncode < 0:
            # Killed by a signal: the child said nothing about why, so its last
            # lines are only context. They used to be the whole error -- a
            # 23,691-page sync OOM-killed on Azure was reported as one of its
            # 404 warnings.
            error = "\n".join([killed_by(-returncode), *(["last output:", *tail] if tail else [])])
        logger.error("Sync worker failed (exit %s): %s", returncode, " / ".join(error.splitlines()))
        # A child that died wrote no trace of its own: this one says it ended.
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
    """Why a sync worker ended on a signal, in words an operator can act on."""

    import signal

    try:
        name = signal.Signals(signum).name
    except ValueError:
        name = f"signal {signum}"
    if signum == 9:  # SIGKILL on every POSIX system; Windows has no such member
        return (
            "the sync worker was killed (SIGKILL); in a container that is almost always "
            "the memory limit. Nothing it read after its last commit was recorded: raise "
            "the indexer's memory or split the source"
        )
    return f"the sync worker was killed by {name}"


#: Lines of a successful child's stderr repeated in this process's log.
FORWARDED_LOG_LINES = 200


def _forward_child_log(stderr: str | None) -> None:
    """Repeat what a successful sync logged, where an operator can read it.

    The child's warnings -- a page that could not be fetched, a file that would
    not parse -- reached only its stderr, which was read on failure alone. So a
    sync that kept 1 of 80 pages logged nothing anywhere and called itself
    healthy; the only trace was a count in a checkpoint.
    """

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
    """Run the child, forwarding progress lines as they arrive.

    Without a progress callback this is ``subprocess.run`` and behaves exactly
    as it always did. With one, stdout is read line by line — the only way to
    see progress *during* a multi-minute sync rather than after it — while
    stderr stays fully buffered, because it is only read on failure and
    draining two pipes by hand is how you deadlock on a full one.
    """
    # The child's stdout is its report, so it hands its trace back in it
    # rather than writing spans to a log nobody reads (`telemetry.sync_trace`).
    from pheasant.sync import provenance

    env = {
        **os.environ,
        CHILD_ENV: "1",
        **(cancel_watch.child_env() if cancel_watch else {}),
        # Who the sync is for, so the child's stewardship rows can say so.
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
    """Drain both pipes while enforcing total and no-progress deadlines.

    Reading stdout in the caller thread made its later ``wait(timeout=...)``
    unreachable until the child exited. It also left stderr undrained, so a
    noisy failure could fill that pipe and deadlock both processes. Dedicated
    readers make the watchdog independent of either pipe's activity.
    """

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

        # Only stdout is protocol progress. Repeated stderr warnings from a
        # stuck child must not keep the watchdog alive indefinitely.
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
    """A :class:`SyncEngine` whose syncs happen in a child process.

    Everything else — the graph, the search index, the state store — is the
    real engine, reached by attribute proxying. Only the three methods that
    *index* are replaced, so the watcher, the scheduler and the startup pass
    keep calling exactly what they always called and simply stop competing
    with the server for CPU.
    """

    def __init__(self, engine: Any, config_path: str | Path) -> None:
        # Bypass __getattr__ for our own attributes.
        object.__setattr__(self, "_engine", engine)
        object.__setattr__(self, "_config_path", str(config_path))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._engine, name)

    def _cancel_watch(self, source_name: str, request_id: str | None = None) -> Any:
        """The supervisor's watch over one source's child (`sync/cancellation.py`).

        Only a single-source child is ever ended: a sync-all child holds every
        source's pass, and ending it for one cancel would stop the rest.
        """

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
        """The result of a child that was ended after a cancel, written down."""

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
            # Whatever the child committed before it was ended is published.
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
        # Role-split fleets reuse a supervised interpreter across all of this
        # process's producers. The standalone subprocess contract stays intact.
        config = getattr(self._engine, "config", None)
        if config is not None and config.sync.queue.enabled:
            from pheasant.sync.lanes import lane_count
            from pheasant.sync.writer import run

            return run(*args, slots=lane_count(config), **kwargs)
        return run_sync(*args, **kwargs)

    def _can_delegate(self) -> bool:
        """Can a child process reconstruct *this* engine from disk?

        Existence of the config file is not enough: it has to describe the
        same state directory. An engine built from an in-memory config —
        embedded use, `pheasant up`, and every test that calls
        ``create_app(config=...)`` — may point at a config file that is a stub
        or belongs to a different knowledge base, and handing that to a child
        would index the wrong directory entirely. When in doubt we index
        in-process: correct, just not isolated.

        The answer cannot change while the process runs, so it is computed
        once.
        """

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
            # In-process fallback: the engine's hook takes four positional
            # arguments, the worker's takes one dict. Adapt rather than make
            # callers care which path they landed on.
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
        """Run an ordinary sync or queued graph control operation in a child."""

        if not self._can_delegate():
            return self._engine.apply_index_task(
                task,
                on_progress=_as_engine_hook(on_progress),
            )
        from pheasant.ingestion.pipeline import utc_now
        from pheasant.sync import request_ledger

        # Control tasks (prune, replace, delete) are not syncs anyone cancels.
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
            # The lanes run it (`sync/lanes.py`): a sync-all child would
            # drain the shared queue itself, ahead of everything waiting.
            return publish_sources(
                self._engine, mode, max_depth=max_depth, full_scan=full_scan, scheduled=scheduled
            )
        if scheduled:
            # The beat syncs only pipelines that run by themselves. A sync-all
            # child does not know it was the beat, so when any enabled source
            # is paused or manual, each of the others gets its own child.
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
        # A child-process failure has no per-source result payload. Returning
        # an empty list made callers conclude that there were zero failures
        # and mark the UI job succeeded even though the worker exited nonzero.
        # Preserve the failure as one synthetic result so every caller's
        # existing ``status in {failed, timeout}`` check sees it.
        if not results and report.get("status") != "ok":
            return [self._empty(None, report)]
        return results

    def startup(self, on_progress: Any = None) -> list[Any]:
        engine = self._engine
        engine.paths.ensure()
        engine.state.migrate()
        # Deliberately NOT rebuilding the node index here: that is hundreds of
        # thousands of rows of CPU work, and doing it in the serving process is
        # the exact starvation this class exists to avoid (it cost a 95s graph
        # search when it ran here). The worker builds it — see the CLI sync
        # path — and until it exists, graph search falls back to scanning.
        engine.reconcile_embeddings()
        from pheasant.sync.pipeline import startup_sources

        enabled = engine.enabled_sources()
        names = startup_sources(enabled, getattr(engine, "config", None))
        from pheasant.sync.lanes import lanes_enabled, publish_sources

        if names and self._can_delegate() and lanes_enabled(getattr(engine, "config", None)):
            return publish_sources(engine, "incremental", names=names)
        # The normal deployment starts every enabled source. Delegate that as
        # one sync-all child so the engine can apply its bounded source-level
        # parallelism and rebuild the shared graph index once at the end.
        if names and len(names) == len(enabled) and self._can_delegate():
            return self.sync_all("incremental", on_progress=on_progress)
        results = []
        for name in names:
            results.append(self.sync_source(name, "incremental", on_progress=on_progress))
        return results

    def _adopt(self, report: dict[str, Any]) -> list[Any]:
        """Turn the worker's report into SyncResults and pick up its graph."""

        from pheasant.sync.engine import SyncResult

        for item in report.get("results") or []:
            # The child's sync trace, written where this process's logs go.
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
    """Adapt the worker's dict-shaped callback to the engine's positional one.

    The two differ because they cross different boundaries: the worker's
    arrives as parsed NDJSON from a child process, the engine's is a plain
    call inside one. Callers should not have to know which path ran.
    """
    if on_progress is None:
        return None

    # Five arguments, so the engine passes ``meta`` -- the source the update is
    # about. With four, a several-source job in process filed every update
    # under one placeholder row instead of each source's own.
    def hook(
        phase: str, current: int, total: int | None, detail: str, meta: dict | None = None
    ) -> None:
        on_progress(
            {"phase": phase, "current": current, "total": total, "detail": detail, "meta": meta}
        )

    return hook


def _parse_report(stdout: str, source_name: str | None) -> dict[str, Any]:
    """Pull the JSON report out of the child's output.

    Anything the child logged before the report is ignored rather than fatal —
    a stray warning on stdout should not turn a good sync into a failed one.
    """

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
