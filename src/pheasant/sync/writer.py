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
from pheasant.upkeep import pressure

logger = logging.getLogger(__name__)
_sessions: dict[str, Session] = {}
_gate = threading.Lock()
STOP_SECONDS = 20.0
LINK_IDLE_SECONDS = 300.0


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
            session.independent_links = key != path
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


def tend(config_path: str | Path, slots: int, owner: str, *, start: bool = True) -> None:
    key = str(Path(config_path).resolve())
    with _gate:
        session = _sessions.get(key)
        if session is None:
            session = _sessions[key] = Session(key, slots)
    session.tend(owner, start)


class _Child:
    def __init__(self, path: str, slots: int, owner: str | None, pending: dict, cond: Any) -> None:
        self.token = uuid.uuid4().hex
        self.stamp = Path(path).read_bytes()
        self.owner = owner
        self.slots = slots
        self.active = 0
        self.errors: deque[str] = deque(maxlen=10)
        self.write_lock = threading.Lock()
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-u",
                "-m",
                "pheasant.sync.writer",
                path,
                str(slots),
                *([owner] if owner else []),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env={**os.environ, CHILD_ENV: "1", SUPERVISOR_ENV: self.token},
        )

        def read_stdout(stream: Any) -> None:
            try:
                for line in stream:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    with cond:
                        target = pending.get(str(event.get("rid") or ""))
                    if target is not None and target[0] is self:
                        target[1].put(event)
            finally:
                stream.close()
                with cond:
                    waiting = [events for child, events in pending.values() if child is self]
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

    @property
    def alive(self) -> bool:
        return self.process.poll() is None

    def send(self, message: dict) -> None:
        assert self.process.stdin is not None
        with self.write_lock:
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()

    def stop(self) -> None:
        if self.process.stdin:
            try:
                self.process.stdin.close()
            except OSError:
                pass
        try:
            self.process.wait(timeout=STOP_SECONDS)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)

    def end(self) -> None:
        from pheasant.sync.worker import end_child

        end_child(self.process)


class Session:
    def __init__(self, path: str, slots: int = 1):
        self.path = path
        self.slots = max(1, int(slots or 1))
        self.cond = threading.Condition()
        self.pending: dict[str, tuple[_Child, queue.Queue]] = {}
        self.current: _Child | None = None
        self.finishing: _Child | None = None
        self.independent_links = False
        self.expiry: threading.Timer | None = None
        self.owner: str | None = None
        self.active = 0

    @property
    def process(self) -> subprocess.Popen | None:
        return self.current.process if self.current is not None else None

    def widen(self, slots: int) -> None:
        with self.cond:
            if int(slots or 1) > self.slots:
                self.slots = int(slots)
                self.cond.notify_all()

    def tend(self, owner: str, start: bool = True) -> None:
        with self.cond:
            self.owner = owner
            if not start:
                return
            child = self.current
            if child is None or not child.alive or (child.owner != owner and not child.active):
                self._ready()

    def stop(self) -> None:
        with self.cond:
            self._cancel_expiry()
            children = [c for c in (self.current, self.finishing) if c is not None]
            self.current = self.finishing = None
        for child in children:
            child.stop()

    def _outdated(self, child: _Child) -> bool:
        return (
            not child.alive
            or child.slots < self.slots
            or (self.owner is not None and child.owner != self.owner)
            or child.stamp != Path(self.path).read_bytes()
        )

    def _ready(self) -> _Child | None:
        child = self.current
        if child is not None and not self._outdated(child):
            return child
        if child is not None:
            if child.active and self.finishing is not None:
                return None
            self._hand_over(child)
        self.current = _Child(self.path, self.slots, self.owner, self.pending, self.cond)
        return self.current

    def _hand_over(self, child: _Child) -> None:
        if self.current is child:
            self.current = None
        if child.active:
            self.finishing = child
            try:
                child.send({"op": "retire"})
            except (OSError, ValueError):
                logger.debug("the finishing writer has already closed", exc_info=True)
            return
        if self.finishing is child:
            self.finishing = None
        threading.Thread(target=child.stop, name="pheasant-writer-stop", daemon=True).start()

    def run(
        self, request: dict, timeout: float, on_progress: Any, cancel_watch: Any = None
    ) -> dict:
        started = time.monotonic()
        while True:
            report = self._attempt(request, timeout, on_progress, cancel_watch)
            if report.pop("restarting", False) and time.monotonic() - started < timeout:
                continue
            return report

    def _claim(self, rid: str, events: queue.Queue) -> _Child:
        with self.cond:
            while True:
                child = self._ready() if self.active < self.slots else None
                if child is not None:
                    self._cancel_expiry()
                    self.pending[rid] = (child, events)
                    self.active += 1
                    child.active += 1
                    return child
                self.cond.wait()

    def _attempt(
        self, request: dict, timeout: float, on_progress: Any, cancel_watch: Any = None
    ) -> dict:
        from pheasant.sync.worker import DEFAULT_INACTIVITY_TIMEOUT_S, PROGRESS_MARKER

        rid = uuid.uuid4().hex
        events: queue.Queue = queue.Queue()
        try:
            child = self._claim(rid, events)
        except Exception as exc:
            logger.exception("writer could not start")
            return {"status": "failed", "error": str(exc), "results": []}
        started = time.monotonic()
        last = started
        doing = "it started"
        retire = False
        try:
            if cancel_watch is not None:
                cancel_watch.token = child.token
            child.send({**request, "rid": rid})
            while True:
                now = time.monotonic()
                if cancel_watch is not None and cancel_watch.overdue():
                    retire = True
                    if child.active <= 1:
                        child.end()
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
                    retire = report.get("status") != "ok" and not report.pop("clean", False)
                    return report
        except Exception as exc:
            logger.exception("writer request failed")
            retire = True
            return {
                "status": "timeout" if isinstance(exc, TimeoutError) else "failed",
                "error": str(exc)
                if isinstance(exc, TimeoutError)
                else "\n".join([str(exc), *list(child.errors)[-3:]]),
                "results": [],
            }
        finally:
            with self.cond:
                self.pending.pop(rid, None)
                self.active -= 1
                child.active -= 1
                self._settle(child, retire or pressure.last_step() >= 4)
                self.cond.notify_all()

    def _cancel_expiry(self) -> None:
        if self.expiry is not None:
            self.expiry.cancel()
            self.expiry = None

    def _arm_expiry(self, child: _Child) -> None:
        # Identity checks also cover a cancelled timer already waiting on cond.
        def expire() -> None:
            with self.cond:
                if self.expiry is not timer or self.current is not child or child.active:
                    return
                self.expiry = None
                self.current = None
            child.stop()

        timer = threading.Timer(LINK_IDLE_SECONDS, expire)
        timer.daemon = True
        self.expiry = timer
        timer.start()

    def _settle(self, child: _Child, retire: bool) -> None:
        if child is self.finishing:
            if not child.active:
                self._hand_over(child)
            return
        if child is not self.current:
            return
        if not retire:
            if self.independent_links and not child.active:
                self._arm_expiry(child)
            return
        if child.active and self.finishing is not None:
            child.slots = 0
            return
        self._hand_over(child)


def serve(path: str, slots: int = 1, owner: str | None = None) -> None:
    from pheasant.config.loader import load_config
    from pheasant.sync import failures
    from pheasant.sync.engine import SyncEngine
    from pheasant.sync.queue import IndexTask
    from pheasant.sync.worker import DEFAULT_LEASE_WAIT_S, PROGRESS_MARKER

    engine = SyncEngine(load_config(Path(path)), defer_persisted_graph_load=True)
    engine.config.sync.concurrency.lock_timeout_seconds = DEFAULT_LEASE_WAIT_S
    slots = max(1, int(slots or 1))
    out = threading.Lock()
    state = threading.Lock()
    running = {"count": 0, "retiring": False}
    if owner and engine.vectors is not None:
        from pheasant.sync.meaning import Catcher

        engine.embeds_later = True
        engine.meaning = Catcher(engine, owner).start()

    def retire() -> None:
        with state:
            running["retiring"] = True
        if getattr(engine, "meaning", None) is not None:
            engine.meaning.stop(0)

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
                report = {"status": "failed", "error": "the writer is restarting"}
                report.update(results=[], restarting=True)
                emit({"marker": "pheasant.writer.result", "rid": rid, "report": report})
                return report
            if running["count"] == 0 and engine._graph_loaded:
                published = engine.graph_store.published_generation(engine.config.knowledge_base_id)
                if published and published["generation_id"] != engine._loaded_graph_generation:
                    engine.reload_graph()
            running["count"] += 1
        stage = {"known": False, "wrote": False}
        try:
            with failures.staged() as stage:
                report = perform(request, progress)
        except Exception as exc:
            logger.exception("writer task failed")
            report = {"status": "failed", "error": str(exc), "results": []}
        clean = report["status"] != "ok" and stage["known"] and not stage["wrote"]
        if clean:
            report["clean"] = True
        with state:
            running["count"] -= 1
            idle = running["count"] == 0 and not running["retiring"]
        if report["status"] != "ok" and not clean:
            retire()
        elif idle:
            release = getattr(engine.graph_builder.graph, "release_clean_cache", None)
            if release is not None:
                release()
        if os.environ.get("PHEASANT_WRITER_MEMORY") == "1":
            from pheasant.sync.window import WRITER, memory_sample

            role = (
                "links"
                if (request.get("payload") or {}).get("operation") == "recover_links"
                else "sync"
            )
            # The child has no logging configuration. Its parent captures stderr.
            print(
                "writer memory",
                json.dumps(memory_sample(role, idle, WRITER)),
                file=sys.stderr,
                flush=True,
            )
        _flush_meter()
        emit({"marker": "pheasant.writer.result", "rid": rid, "report": report})
        return report

    def perform(request: dict, progress: Any) -> dict:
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

        return {
            "status": "failed" if any(r.status in FAILED_SYNC_STATUSES for r in results) else "ok",
            "results": [asdict(r) for r in results],
            "writer_pid": os.getpid(),
        }

    executor = ThreadPoolExecutor(max_workers=slots, thread_name_prefix="pheasant-lane")
    try:
        for line in sys.stdin:
            try:
                request = json.loads(line)
            except ValueError:
                continue
            if request.get("op") == "retire":
                retire()
                continue
            if slots == 1:
                report = handle(request)
                if report["status"] != "ok" and not report.get("clean"):
                    break
                continue
            executor.submit(copy_context().run, handle, request)
    finally:
        executor.shutdown(wait=True)
        if getattr(engine, "meaning", None) is not None:
            engine.meaning.stop()
        engine.close()


def _flush_meter() -> None:
    from pheasant.telemetry.usage import METER

    try:
        METER.flush()
    except Exception:  # noqa: BLE001 - a missed flush is retried by the next one
        logger.debug("usage could not be flushed after a writer task", exc_info=True)


if __name__ == "__main__":
    serve(
        sys.argv[1],
        int(sys.argv[2]) if len(sys.argv) > 2 else 1,
        sys.argv[3] if len(sys.argv) > 3 else None,
    )
