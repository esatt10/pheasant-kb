from __future__ import annotations

import atexit
import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import asdict
from pathlib import Path
from typing import Any

from pheasant.sync.cancellation import SUPERVISOR_ENV
from pheasant.telemetry.sync_trace import CHILD_ENV

logger = logging.getLogger(__name__)
_sessions: dict[str, Session] = {}
_gate = threading.Lock()


def run(
    config_path: str | Path,
    source_name: str | None = None,
    mode: str = "incremental",
    *,
    timeout: float = 21600,
    full_scan: bool = False,
    depth: int | None = None,
    on_progress: Any = None,
    task_payload: dict | None = None,
    cancel_watch: Any = None,
    slots: int = 1,
) -> dict:
    path = str(Path(config_path).resolve())
    key = path
    if (task_payload or {}).get("operation") == "recover_links" and os.environ.get(
        "PHEASANT_INDEPENDENT_LINKS"
    ) == "1":
        key, slots = path + "\0links", 1
    with _gate:
        session = _sessions.get(key)
        if session is None:
            session = _sessions[key] = Session(path, slots)
        else:
            session.widen(slots)
    return session.run(
        {
            "source": source_name,
            "mode": mode,
            "full_scan": full_scan,
            "depth": depth,
            "payload": task_payload,
        },
        timeout,
        on_progress,
        cancel_watch,
    )


def close() -> None:
    with _gate:
        sessions = list(_sessions.values())
        _sessions.clear()
    for session in sessions:
        session.stop()


atexit.register(close)


class Session:
    def __init__(self, path: str, slots: int = 1):
        self.path = path
        self.slots = max(1, int(slots or 1))
        self.cond = threading.Condition()
        self.write_lock = threading.Lock()
        self.process: subprocess.Popen | None = None
        self.generation = 0
        self.pending: dict[str, tuple[int, queue.Queue]] = {}
        self.active = 0
        self.retiring = False
        self.errors: deque[str] = deque(maxlen=10)
        self.stamp: bytes | None = None
        self.token = uuid.uuid4().hex

    def widen(self, slots: int) -> None:
        with self.cond:
            if int(slots or 1) > self.slots:
                self.slots = int(slots)
                if self.process is not None:
                    self.retiring = True
                self.cond.notify_all()

    def start(self) -> None:
        stamp = Path(self.path).read_bytes()
        if self.process is not None and self.process.poll() is None:
            if stamp == self.stamp:
                return
            if self.active:
                self.retiring = True
                return
        self.stop()
        self.stamp = stamp
        self.generation += 1
        self.token = uuid.uuid4().hex
        self.process = subprocess.Popen(
            [sys.executable, "-u", "-m", "pheasant.sync.writer", self.path, str(self.slots)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env={**os.environ, CHILD_ENV: "1", SUPERVISOR_ENV: self.token},
        )
        generation = self.generation

        def read_stdout(stream: Any) -> None:
            try:
                for line in stream:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    with self.cond:
                        target = self.pending.get(str(event.get("rid") or ""))
                    if target is not None and target[0] == generation:
                        target[1].put(event)
            finally:
                stream.close()
                with self.cond:
                    waiting = [q for gen, q in self.pending.values() if gen == generation]
                for events in waiting:
                    events.put(None)

        def read_stderr(stream: Any) -> None:
            try:
                for line in stream:
                    text = line.strip()
                    if text:
                        self.errors.append(text)
                        logger.info("writer: %s", text)
            finally:
                stream.close()

        for target, stream in (
            (read_stdout, self.process.stdout),
            (read_stderr, self.process.stderr),
        ):
            threading.Thread(
                target=target,
                args=(stream,),
                name=f"pheasant-writer-{target.__name__}",
                daemon=True,
            ).start()

    def stop(self) -> None:
        process, self.process = self.process, None
        if process is None:
            return
        if process.stdin:
            try:
                process.stdin.close()
            except OSError:
                pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)

    def end(self) -> None:
        from pheasant.sync.worker import end_child

        process, self.process = self.process, None
        if process is not None:
            end_child(process)

    def _retire(self) -> None:
        if self.active <= 1:
            self.stop()
            self.retiring = False
        else:
            self.retiring = True

    def run(
        self, request: dict, timeout: float, on_progress: Any, cancel_watch: Any = None
    ) -> dict:
        from pheasant.sync.worker import DEFAULT_INACTIVITY_TIMEOUT_S, PROGRESS_MARKER

        rid = uuid.uuid4().hex
        events: queue.Queue = queue.Queue()
        with self.cond:
            while self.active >= self.slots or (self.retiring and self.active > 0):
                self.cond.wait()
            if self.retiring:
                self.stop()
                self.retiring = False
            try:
                self.start()
            except Exception as exc:
                logger.exception("writer could not start")
                return {"status": "failed", "error": str(exc), "results": []}
            process = self.process
            self.pending[rid] = (self.generation, events)
            self.active += 1
        started = time.monotonic()
        last = started
        doing = "it started"
        try:
            assert process is not None and process.stdin is not None
            if cancel_watch is not None:
                cancel_watch.token = self.token
            with self.write_lock:
                process.stdin.write(json.dumps({**request, "rid": rid}) + "\n")
                process.stdin.flush()
            while True:
                now = time.monotonic()
                if cancel_watch is not None and cancel_watch.overdue():
                    with self.cond:
                        if self.active <= 1:
                            self.end()
                            self.retiring = False
                        else:
                            self.retiring = True
                    from pheasant.sync.supervision import SyncForcedStop

                    return {
                        "status": "cancelled",
                        "forced": True,
                        "error": str(SyncForcedStop(cancel_watch)),
                        "results": [],
                    }
                if now - started >= timeout or now - last >= DEFAULT_INACTIVITY_TIMEOUT_S:
                    raise TimeoutError(
                        f"the sync ran past its {timeout / 60:.0f}-minute limit while {doing}"
                        if now - started >= timeout
                        else f"the sync made no progress for {(now - last) / 60:.0f} minutes"
                        f" while {doing}"
                    )
                try:
                    event = events.get(timeout=min(0.5, max(0.01, timeout - (now - started))))
                except queue.Empty:
                    continue
                if event is None:
                    raise RuntimeError("writer exited before acknowledging the task")
                if event.get("marker") == PROGRESS_MARKER:
                    last = time.monotonic()
                    doing = " ".join(
                        str(part) for part in (event.get("phase"), event.get("detail")) if part
                    )
                    if cancel_watch is not None:
                        cancel_watch.note_phase(event.get("phase"))
                    if on_progress is not None:
                        try:
                            on_progress(event)
                        except Exception:
                            logger.debug("progress callback failed", exc_info=True)
                elif event.get("marker") == "pheasant.writer.result":
                    report = event["report"]
                    if report.get("status") != "ok":
                        with self.cond:
                            self._retire()
                    return report
        except Exception as exc:
            logger.exception("writer request failed")
            with self.cond:
                self._retire()
            return {
                "status": "timeout" if isinstance(exc, TimeoutError) else "failed",
                "error": str(exc)
                if isinstance(exc, TimeoutError)
                else "\n".join([str(exc), *list(self.errors)[-3:]]),
                "results": [],
            }
        finally:
            with self.cond:
                self.pending.pop(rid, None)
                self.active -= 1
                if self.retiring and self.active == 0:
                    self.stop()
                    self.retiring = False
                self.cond.notify_all()


def serve(path: str, slots: int = 1) -> None:
    from pheasant.config.loader import load_config
    from pheasant.sync.engine import SyncEngine
    from pheasant.sync.queue import IndexTask
    from pheasant.sync.worker import DEFAULT_LEASE_WAIT_S, PROGRESS_MARKER

    engine = SyncEngine(load_config(Path(path)), defer_persisted_graph_load=True)
    engine.config.sync.concurrency.lock_timeout_seconds = DEFAULT_LEASE_WAIT_S
    slots = max(1, int(slots or 1))
    out = threading.Lock()
    state = threading.Lock()
    running = {"count": 0, "retiring": False}

    def emit(event: dict) -> None:
        line = json.dumps(event)
        with out:
            print(line, flush=True)

    def handle(request: dict) -> dict:
        rid = request.get("rid")

        def progress(
            phase: str, current: int, total: int | None, detail: str, meta: dict | None = None
        ) -> None:
            emit(
                {
                    "marker": PROGRESS_MARKER,
                    "rid": rid,
                    "phase": phase,
                    "current": current,
                    "total": total,
                    "detail": detail,
                    "meta": meta,
                }
            )

        with state:
            if running["retiring"]:
                return {"status": "failed", "error": "the writer is restarting", "results": []}
            if running["count"] == 0 and engine._graph_loaded:
                published = engine.graph_store.published_generation(engine.config.knowledge_base_id)
                if published and published["generation_id"] != engine._loaded_graph_generation:
                    engine.reload_graph()
            running["count"] += 1
        report: dict
        try:
            source = request["source"]
            payload = request.get("payload")
            if payload is not None:
                payload = dict(payload)
                attempt = int(payload.pop("_delivery_attempt", 0) or 0)
                payload.update(max_depth=request.get("depth"), full_scan=request["full_scan"])
                result = engine.apply_index_task(
                    IndexTask(
                        id=str(payload.get("_task_id") or "writer-task"),
                        source_id=source,
                        mode=request["mode"],
                        payload=payload,
                        attempts=attempt,
                    ),
                    on_progress=progress,
                )
                results = [result]
            elif source is None:
                engine.ensure_node_index()
                results = engine.sync_all(
                    request["mode"],
                    max_depth=request.get("depth"),
                    full_scan=request["full_scan"],
                    on_progress=progress,
                )
            else:
                engine.ensure_node_index()
                results = [
                    engine.sync_source(
                        source,
                        request["mode"],
                        max_depth=request.get("depth"),
                        full_scan=request["full_scan"],
                        on_progress=progress,
                    )
                ]
            from pheasant.job_snapshots import FAILED_SYNC_STATUSES

            report = {
                "status": "failed"
                if any(r.status in FAILED_SYNC_STATUSES for r in results)
                else "ok",
                "results": [asdict(r) for r in results],
                "writer_pid": os.getpid(),
            }
        except Exception as exc:
            logger.exception("writer task failed")
            report = {"status": "failed", "error": str(exc), "results": []}
        with state:
            running["count"] -= 1
            if report["status"] != "ok":
                running["retiring"] = True
            idle = running["count"] == 0 and not running["retiring"]
        if idle:
            release = getattr(engine.graph_builder.graph, "release_clean_cache", None)
            if release is not None:
                release()
        _flush_meter()
        emit({"marker": "pheasant.writer.result", "rid": rid, "report": report})
        return report

    executor = ThreadPoolExecutor(max_workers=slots, thread_name_prefix="pheasant-lane")
    try:
        for line in sys.stdin:
            try:
                request = json.loads(line)
            except ValueError:
                continue
            if slots == 1:
                if handle(request)["status"] != "ok":
                    break
                continue
            executor.submit(copy_context().run, handle, request)
    finally:
        executor.shutdown(wait=True)
        engine.close()


def _flush_meter() -> None:
    from pheasant.telemetry.usage import METER

    try:
        METER.flush()
    except Exception:  # noqa: BLE001 - a missed flush is retried by the next one
        logger.debug("usage could not be flushed after a writer task", exc_info=True)


if __name__ == "__main__":
    serve(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 1)
