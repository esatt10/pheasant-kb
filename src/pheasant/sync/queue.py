from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence.document_timings import stamp as timing_stamp
from pheasant.persistence.heartbeat import WARN_EVERY
from pheasant.sync import request_ledger as requests
from pheasant.telemetry.interactions import inject_traceparent
from pheasant.telemetry.spans import instrument

logger = logging.getLogger(__name__)

PENDING = "pending"
INFLIGHT = "inflight"
DONE = "done"
DEAD = "dead"

DEFAULT_VISIBILITY_SECONDS = 300.0

MAX_HEARTBEAT_INTERVAL_SECONDS = 10.0

DEFAULT_MAX_ATTEMPTS = 3

CLAIM_ATTEMPTS = 8


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.isoformat()


def owner_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


@dataclass
class IndexTask:
    id: str
    source_id: str
    mode: str = "incremental"
    payload: dict[str, Any] = field(default_factory=dict)
    attempts: int = 0
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    publish_id: str = field(default_factory=lambda: uuid.uuid4().hex, repr=False, compare=False)
    handle: Any = None

    @property
    def max_depth(self) -> int | None:
        value = self.payload.get("max_depth")
        return None if value is None else int(value)

    @property
    def full_scan(self) -> bool:
        return bool(self.payload.get("full_scan", False))

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source": self.source_id,
            "mode": self.mode,
            "attempts": self.attempts,
            "max_attempts": self.max_attempts,
            **({"payload": self.payload} if self.payload else {}),
        }


class TaskQueue:
    def publish(self, task: IndexTask) -> IndexTask:
        raise NotImplementedError

    def claim(self, owner: str, *, visibility_seconds: float = DEFAULT_VISIBILITY_SECONDS) -> Any:
        raise NotImplementedError

    def ack(self, task: IndexTask) -> None:
        raise NotImplementedError

    def nack(self, task: IndexTask, error: str, *, retry_in_seconds: float = 30.0) -> None:
        raise NotImplementedError

    def heartbeat(
        self, task: IndexTask, *, visibility_seconds: float = DEFAULT_VISIBILITY_SECONDS
    ) -> None: ...
    def depth(self) -> dict[str, int]:
        raise NotImplementedError

    def outstanding(self, limit: int = 50) -> list[dict[str, Any]] | None:
        return None

    def close(self) -> None: ...


class NatsQueue(TaskQueue):
    CONNECT_DEADLINE_SECONDS = 10.0

    def __init__(
        self,
        servers: list[str],
        *,
        stream: str = "PHEASANT_INDEX",
        subject: str = "pheasant.index.tasks",
        durable: str = "pheasant-indexers",
        connect_timeout: float = 5.0,
        state: Any = None,
    ) -> None:
        try:
            import nats  # noqa: F401
        except ImportError as exc:
            raise QueueUnavailable(
                "the work queue needs nats-py, a core dependency: reinstall pheasant-kb"
            ) from exc
        self.servers = list(servers)
        self.stream = stream
        self.subject = subject
        self.dead_subject = f"{subject}.dead"
        self.durable = durable
        self.dead_durable = f"{durable}-dead"
        self.connect_timeout = float(connect_timeout)
        self.state = state
        self._loop: Any = None
        self._thread: threading.Thread | None = None
        self._client: Any = None
        self._js: Any = None
        self._subscription: Any = None
        self._dead_subscription: Any = None
        self._loop_lock = threading.RLock()

    def _run(self, coroutine: Any) -> Any:
        import asyncio

        with self._loop_lock:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                self._thread = threading.Thread(
                    target=self._loop.run_forever,
                    name="pheasant-nats-queue-loop",
                    daemon=True,
                )
                self._thread.start()
            loop = self._loop
        return asyncio.run_coroutine_threadsafe(coroutine, loop).result()

    def _connect(self) -> Any:
        with self._loop_lock:
            if self._js is not None:
                if self._client is None or not getattr(self._client, "is_closed", False):
                    return self._js
                self._js = None
                self._subscription = None
                self._dead_subscription = None

            async def setup() -> Any:
                import asyncio

                import nats

                try:
                    self._client = await asyncio.wait_for(
                        nats.connect(servers=self.servers, connect_timeout=self.connect_timeout),
                        timeout=max(self.connect_timeout, self.CONNECT_DEADLINE_SECONDS),
                    )
                except Exception as exc:
                    raise QueueUnavailable(
                        f"JetStream at {', '.join(self.servers)} is unreachable: "
                        f"{type(exc).__name__}: {exc}"
                    ) from exc
                js = self._client.jetstream()
                try:
                    from nats.js.api import RetentionPolicy

                    await js.add_stream(
                        name=self.stream,
                        subjects=self._stream_subjects(),
                        retention=RetentionPolicy.WORK_QUEUE,
                    )
                except Exception:
                    logger.debug("JetStream stream %s already exists", self.stream)
                    try:
                        info = await js.stream_info(self.stream)
                        retention = str(getattr(info.config, "retention", "") or "")
                        if "limits" in retention.lower():
                            logger.info(
                                "JetStream stream %s uses limits retention, so acked "
                                "tasks are never removed; recreate it (drained) to "
                                "get work-queue retention",
                                self.stream,
                            )
                        subjects = set(getattr(info.config, "subjects", None) or [])
                        wanted = set(self._stream_subjects())
                        if not wanted.issubset(subjects):
                            config = info.config
                            config.subjects = sorted(subjects | wanted)
                            await js.update_stream(config)
                    except Exception:
                        logger.warning(
                            "Could not add subjects %s to stream %s",
                            sorted(set(self._stream_subjects())),
                            self.stream,
                            exc_info=True,
                        )
                return js

            self._js = self._run(setup())
            return self._js

    def _stream_subjects(self) -> list[str]:
        return [self.subject, self.dead_subject]

    def _publish_subject(self, task: IndexTask) -> str:
        return self.subject

    @instrument(
        "nats.publish",
        kind="PRODUCER",
        attributes={"messaging.system": "nats", "messaging.operation": "publish"},
    )
    def publish(self, task: IndexTask) -> IndexTask:
        js = self._connect()
        subject = self._publish_subject(task)
        request_id = requests.record(self.state, task)
        propagated = inject_traceparent({})
        if propagated:
            task.payload["traceparent"] = propagated["traceparent"]
        from pheasant.sync import provenance

        provenance.stamp(task.payload)
        task.payload.setdefault("_timing", {}).setdefault("enqueued_at", timing_stamp())
        body = json.dumps(task.as_dict(), sort_keys=True).encode("utf-8")

        async def send() -> None:
            await js.publish(
                subject, body, headers=inject_traceparent({"Nats-Msg-Id": task.publish_id})
            )

        try:
            self._run(send())
        except BaseException:
            requests.discard(self.state, request_id)
            raise
        return task

    def _subscribe(self) -> None:
        with self._loop_lock:
            if self._subscription is not None:
                return
            js = self._connect()

            async def subscribe() -> Any:
                return await js.pull_subscribe(self.subject, durable=self.durable)

            self._subscription = self._run(subscribe())

    def _subscribe_dead(self) -> None:
        with self._loop_lock:
            if self._dead_subscription is not None:
                return
            js = self._connect()

            async def subscribe() -> Any:
                return await js.pull_subscribe(
                    self.dead_subject,
                    durable=self.dead_durable,
                )

            self._dead_subscription = self._run(subscribe())

    def claim(
        self, owner: str, *, visibility_seconds: float = DEFAULT_VISIBILITY_SECONDS
    ) -> IndexTask | None:
        self._subscribe()

        async def pull() -> Any:
            try:
                messages = await self._subscription.fetch(1, timeout=1)
            except Exception:
                return None
            return messages[0] if messages else None

        for _ in range(CLAIM_ATTEMPTS):
            message = self._run(pull())
            if message is None:
                return None
            raw = json.loads(message.data.decode("utf-8"))
            task = IndexTask(
                id=str(raw.get("id") or uuid.uuid4().hex),
                source_id=str(raw["source"]),
                mode=str(raw.get("mode") or "incremental"),
                payload=dict(raw.get("payload") or {}),
                attempts=int(message.metadata.num_delivered or 1),
                max_attempts=int(raw.get("max_attempts") or DEFAULT_MAX_ATTEMPTS),
                handle=message,
            )
            if task.attempts > task.max_attempts:
                self.nack(task, "exceeded max_attempts before running")
                continue
            return task
        return None

    def ack(self, task: IndexTask) -> None:
        if task.handle is not None:
            self._run(task.handle.ack())
            requests.close(self.state, requests.request_id_of(task), requests.FINISHED)

    def nack(self, task: IndexTask, error: str, *, retry_in_seconds: float = 30.0) -> None:
        if task.handle is None:
            return
        if task.attempts >= task.max_attempts:
            logger.error(
                "Index task %s for source %s terminated after %d delivery(s): %s",
                task.id,
                task.source_id,
                task.attempts,
                error,
            )
            sequence = getattr(
                getattr(getattr(task.handle, "metadata", None), "sequence", None),
                "stream",
                0,
            )
            dead = {
                **task.as_dict(),
                "attempts": task.attempts,
                "dead_letter": {
                    "error": str(error),
                    "failed_at": _iso(_now()),
                    "deliveries": task.attempts,
                },
            }

            async def publish_dead() -> None:
                await self._connect().publish(
                    self.dead_subject,
                    json.dumps(dead, sort_keys=True).encode("utf-8"),
                    headers={"Nats-Msg-Id": f"dlq:{self.stream}:{sequence or task.id}"},
                )

            self._run(publish_dead())
            self._run(task.handle.term())
            requests.release(self.state, requests.request_id_of(task), dead=True)
            return
        self._run(task.handle.nak(delay=max(0.0, retry_in_seconds)))
        requests.release(self.state, requests.request_id_of(task), dead=False)

    def heartbeat(
        self, task: IndexTask, *, visibility_seconds: float = DEFAULT_VISIBILITY_SECONDS
    ) -> None:
        if task.handle is not None:
            self._run(task.handle.in_progress())

    listing = "ledger"

    def outstanding(self, limit: int = 50) -> list[dict[str, Any]] | None:
        if self.state is None:
            return None
        try:
            rows = requests.open_requests(self.state, limit=limit)
        except Exception:  # noqa: BLE001 - unknown, never "empty"
            logger.debug("could not list the request ledger", exc_info=True)
            return None
        return [
            {
                "id": row["task_id"],
                "request_id": row["id"],
                "source_id": row["source_id"],
                "mode": row["mode"],
                "status": INFLIGHT if row["state"] == requests.CLAIMED else PENDING,
                "enqueued_at": row["requested_at"],
                "visible_at": None,
                "owner": row["claimed_by"],
                "attempts": 0,
                "max_attempts": 0,
                "last_error": None,
            }
            for row in rows
        ]

    def depth(self) -> dict[str, int]:
        async def info() -> Any:
            js = self._js
            main = await js.consumer_info(self.stream, self.durable)
            dead = await js.consumer_info(self.stream, self.dead_durable)
            return main, dead

        try:
            self._connect()
            self._subscribe()
            self._subscribe_dead()
            consumer, dead_consumer = self._run(info())
        except Exception as exc:
            raise QueueUnavailable(f"could not read JetStream depth: {exc}") from exc
        return {
            PENDING: int(getattr(consumer, "num_pending", 0) or 0),
            INFLIGHT: int(getattr(consumer, "num_ack_pending", 0) or 0),
            DONE: int(
                getattr(consumer, "ack_floor", None) and consumer.ack_floor.consumer_seq or 0
            ),
            DEAD: int(getattr(dead_consumer, "num_pending", 0) or 0)
            + int(getattr(dead_consumer, "num_ack_pending", 0) or 0),
        }

    def requeue_dead(self) -> int:
        self._subscribe_dead()
        replayed = 0
        while True:

            async def pull() -> list[Any]:
                try:
                    return await self._dead_subscription.fetch(32, timeout=0.25)
                except Exception:
                    return []

            messages = self._run(pull())
            if not messages:
                return replayed
            for message in messages:
                raw = json.loads(message.data.decode("utf-8"))
                sequence = getattr(
                    getattr(getattr(message, "metadata", None), "sequence", None),
                    "stream",
                    replayed,
                )
                task = IndexTask(
                    id=str(raw.get("id") or uuid.uuid4().hex),
                    source_id=str(raw["source"]),
                    mode=str(raw.get("mode") or "incremental"),
                    payload=dict(raw.get("payload") or {}),
                    attempts=0,
                    max_attempts=int(raw.get("max_attempts") or DEFAULT_MAX_ATTEMPTS),
                    publish_id=f"requeue:{self.stream}:{sequence}",
                )
                self.publish(task)
                self._run(message.ack())
                replayed += 1

    def close(self) -> None:
        if self._client is None:
            return

        async def shutdown() -> None:
            import asyncio

            await self._client.close()
            pending = [
                task for task in asyncio.all_tasks(self._loop) if task is not asyncio.current_task()
            ]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        try:
            self._run(shutdown())
        except Exception:  # pragma: no cover - already closed
            logger.debug("NATS close failed", exc_info=True)
        finally:
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._loop.stop)
                if self._thread is not None:
                    self._thread.join(timeout=5.0)
                try:
                    self._loop.run_until_complete(self._loop.shutdown_asyncgens())
                except Exception:  # pragma: no cover - loop already unusable
                    pass
                self._loop.close()
            self._client = None
            self._js = None
            self._loop = None
            self._thread = None
            self._subscription = None
            self._dead_subscription = None


class QueueUnavailable(RuntimeError): ...


def queue_from_config(config: Any, state: Any) -> TaskQueue | None:
    settings = getattr(config.sync, "queue", None)
    if settings is None or not getattr(settings, "enabled", False):
        return None
    backend = str(getattr(settings, "backend", "nats") or "nats").lower()
    if backend != "nats":
        raise ValueError(
            f"sync.queue.backend is {backend!r}; the work queue is NATS JetStream "
            "(`nats`). The database-backed `local` queue was removed in 2.0."
        )
    from pheasant.sync.partitioned_queue import PartitionedNatsQueue

    return PartitionedNatsQueue(
        list(settings.nats_servers or ["nats://127.0.0.1:4222"]),
        stream=settings.nats_stream,
        subject=settings.nats_subject,
        durable=settings.nats_durable,
        state=state,
        kb_id=str(config.knowledge_base_id),
    )


def drain(
    queue: TaskQueue,
    handler: Any,
    *,
    owner: str | None = None,
    max_tasks: int | None = None,
    idle_timeout: float = 0.0,
    poll_interval: float = 0.5,
    visibility_seconds: float = DEFAULT_VISIBILITY_SECONDS,
) -> list[Any]:
    claimant = owner or owner_id()
    results: list[Any] = []
    idle_since: float | None = None
    while max_tasks is None or len(results) < max_tasks:
        task = queue.claim(claimant, visibility_seconds=visibility_seconds)
        if task is None:
            if idle_timeout <= 0:
                break
            if idle_since is None:
                idle_since = time.monotonic()
            elif time.monotonic() - idle_since >= idle_timeout:
                break
            time.sleep(poll_interval)
            continue
        idle_since = None
        with _keepalive(queue, task, visibility_seconds):
            try:
                results.append(handler(task))
            except Exception as exc:  # noqa: BLE001 - one bad source must not stop the rest
                logger.exception("Task %s (%s) failed", task.id, getattr(task, "source_id", "-"))
                queue.nack(task, f"{type(exc).__name__}: {exc}")
                continue
        queue.ack(task)
    return results


@contextmanager
def _keepalive(queue: TaskQueue, task: IndexTask, visibility_seconds: float):
    interval = _heartbeat_interval(visibility_seconds)
    done = threading.Event()

    def beat() -> None:
        failures = 0
        while not done.wait(interval):
            try:
                queue.heartbeat(task, visibility_seconds=visibility_seconds)
                failures = 0
            except Exception as exc:  # noqa: BLE001 - a missed ping costs a redelivery, not a sync
                failures += 1
                if failures == 1 or failures % WARN_EVERY == 0:
                    logger.warning(
                        "Heartbeat failed for index task %s (%d in a row): %s",
                        task.id,
                        failures,
                        exc,
                    )

    thread = threading.Thread(target=beat, name=f"pheasant-queue-heartbeat-{task.id}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join(timeout=5.0)


def _heartbeat_interval(visibility_seconds: float) -> float:
    return min(MAX_HEARTBEAT_INTERVAL_SECONDS, max(1.0, visibility_seconds / 3.0))
