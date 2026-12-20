from __future__ import annotations

import json
import logging
import threading
import uuid
from collections import defaultdict
from typing import Any

from pheasant.persistence import commit_fence
from pheasant.sync import request_ledger as requests
from pheasant.sync.partitions import LEASE_SECONDS, task_partition
from pheasant.sync.queue import (
    CLAIM_ATTEMPTS,
    DEAD,
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_VISIBILITY_SECONDS,
    DONE,
    INFLIGHT,
    PENDING,
    IndexTask,
    NatsQueue,
    QueueUnavailable,
)

logger = logging.getLogger(__name__)

GROUP = "indexers"

FETCH_SECONDS = 0.2

PARTITION_KEY = "_partition"


class PartitionedNatsQueue(NatsQueue):
    def __init__(self, *args: Any, kb_id: str = "", ownership: Any = None, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.kb_id = kb_id
        self.ownership = ownership
        self._partition_subs: dict[int, Any] = {}
        self._partition_js: Any = None
        self._inflight: dict[int, int] = defaultdict(int)
        self._inflight_lock = threading.Lock()
        self._cursor = 0
        self._pinned: bool | None = None

    def partition_subject(self, partition: int) -> str:
        return f"{self.subject}.p.{int(partition):03d}"

    def _stream_subjects(self) -> list[str]:
        return [*super()._stream_subjects(), f"{self.subject}.p.*"]

    def _publish_subject(self, task: IndexTask) -> str:
        partition = task_partition(task, self.kb_id)
        task.payload[PARTITION_KEY] = partition
        return self.partition_subject(partition)

    def pins(self) -> bool:
        if self._pinned is None:
            self._connect()
            version = getattr(self._client, "connected_server_version", None)
            major = int(getattr(version, "major", 0) or 0)
            minor = int(getattr(version, "minor", 0) or 0)
            self._pinned = (major, minor) >= (2, 11)
        return bool(self._pinned)

    def _partition_sub(self, partition: int) -> Any:
        js = self._connect()
        with self._loop_lock:
            if js is not self._partition_js:
                self._partition_subs = {}
                self._partition_js = js
            if partition in self._partition_subs:
                return self._partition_subs[partition]
            pinned = self.pins()
            subject = self.partition_subject(partition)
            durable = f"{self.durable}-p{int(partition):03d}"

            async def subscribe() -> Any:
                from nats.js.api import ConsumerConfig, PriorityPolicy

                config = ConsumerConfig(durable_name=durable, filter_subject=subject)
                if not pinned:
                    return await js.pull_subscribe(subject, durable=durable, config=config)
                config.priority_groups = [GROUP]
                config.priority_policy = PriorityPolicy.PINNED
                config.priority_timeout = LEASE_SECONDS
                return await js.pull_subscribe(
                    subject, durable=durable, config=config, priority_group=GROUP
                )

            self._partition_subs[partition] = self._run(subscribe())
            return self._partition_subs[partition]

    def release(self, partitions: list[int]) -> None:
        if not partitions or not self.pins():
            return
        client = self._client

        async def unpin() -> None:
            for partition in partitions:
                consumer = f"{self.durable}-p{int(partition):03d}"
                try:
                    await client.request(
                        f"$JS.API.CONSUMER.UNPIN.{self.stream}.{consumer}",
                        json.dumps({"group": GROUP}).encode(),
                        timeout=2,
                    )
                except Exception:  # noqa: BLE001 - the pin expires on its own
                    logger.debug("could not unpin %s", consumer, exc_info=True)

        self._run(unpin())

    def close(self) -> None:
        if self._client is not None and self._partition_subs:
            try:
                self.release(sorted(self._partition_subs))
            except Exception:  # noqa: BLE001 - the pin expires on its own
                logger.debug("could not unpin on close", exc_info=True)
        super().close()

    def subject_counts(self) -> dict[str, int]:
        js = self._connect()

        async def info() -> Any:
            return await js.stream_info(self.stream, subjects_filter=">")

        state = getattr(self._run(info()), "state", None)
        return {str(k): int(v) for k, v in (getattr(state, "subjects", None) or {}).items()}

    def busy(self, partition: int) -> bool:
        with self._inflight_lock:
            return self._inflight.get(int(partition), 0) > 0

    def claim(
        self, owner: str, *, visibility_seconds: float = DEFAULT_VISIBILITY_SECONDS
    ) -> IndexTask | None:
        held = self.ownership.held() if self.ownership is not None else None
        counts = self.subject_counts()
        prefix = f"{self.subject}.p."
        waiting: list[int] = []
        for subject, count in counts.items():
            if not subject.startswith(prefix):
                continue
            partition = int(subject[len(prefix) :])
            if held is not None and partition not in held:
                continue
            with self._inflight_lock:
                ours = self._inflight.get(partition, 0)
            if count > ours:
                waiting.append(partition)
        if waiting:
            waiting.sort()
            start = next((i for i, p in enumerate(waiting) if p >= self._cursor), 0)
            for partition in waiting[start:] + waiting[:start]:
                task = self._claim_from(partition)
                if task is not None:
                    self._cursor = partition + 1
                    return task
        if counts.get(self.subject, 0) and (held is None or 0 in held):
            return self._claim_legacy(owner, visibility_seconds)
        return None

    def _claim_from(self, partition: int) -> IndexTask | None:
        subscription = self._partition_sub(partition)

        async def pull() -> Any:
            try:
                messages = await subscription.fetch(1, timeout=FETCH_SECONDS)
            except Exception:
                return None
            return messages[0] if messages else None

        for _ in range(CLAIM_ATTEMPTS):
            message = self._run(pull())
            if message is None:
                return None
            task = self._task(message, partition)
            if task.attempts > task.max_attempts:
                self.nack(task, "exceeded max_attempts before running")
                continue
            fence = self.ownership.fence(partition) if self.ownership is not None else None
            if self.ownership is not None and fence is None:
                self._run(message.nak(delay=0))
                self._done(partition)
                return None
            stream_seq = int(getattr(getattr(message.metadata, "sequence", None), "stream", 0) or 0)
            mark = commit_fence.Mark(self._sequence(), stream_seq)
            commit_fence.stamp(task.payload, fence, mark)
            return task
        return None

    def _claim_legacy(self, owner: str, visibility_seconds: float) -> IndexTask | None:
        task = super().claim(owner, visibility_seconds=visibility_seconds)
        if task is not None:
            mark = commit_fence.Mark(self._sequence())
            fence = self.ownership.fence(0) if self.ownership is not None else None
            commit_fence.stamp(task.payload, fence, mark)
            task.payload.setdefault(PARTITION_KEY, -1)
        return task

    def _sequence(self) -> int:
        return commit_fence.current_seq(self.state) if self.state is not None else 0

    def _task(self, message: Any, partition: int) -> IndexTask:
        raw = json.loads(message.data.decode("utf-8"))
        with self._inflight_lock:
            self._inflight[partition] += 1
        payload = dict(raw.get("payload") or {})
        payload[PARTITION_KEY] = partition
        return IndexTask(
            id=str(raw.get("id") or uuid.uuid4().hex),
            source_id=str(raw["source"]),
            mode=str(raw.get("mode") or "incremental"),
            payload=payload,
            attempts=int(message.metadata.num_delivered or 1),
            max_attempts=int(raw.get("max_attempts") or DEFAULT_MAX_ATTEMPTS),
            handle=message,
        )

    def _done(self, partition: int) -> None:
        with self._inflight_lock:
            if self._inflight.get(partition, 0) > 0:
                self._inflight[partition] -= 1

    def _settled(self, task: IndexTask) -> None:
        partition = int((task.payload or {}).get(PARTITION_KEY, -1))
        if partition >= 0:
            self._done(partition)

    def ack(self, task: IndexTask) -> None:
        try:
            super().ack(task)
        finally:
            self._settled(task)

    def nack(self, task: IndexTask, error: str, *, retry_in_seconds: float = 30.0) -> None:
        try:
            if commit_fence.FencedOut.code in str(error) and task.handle is not None:
                self._run(task.handle.nak(delay=0))
                requests.release(self.state, requests.request_id_of(task), dead=False)
                return
            super().nack(task, error, retry_in_seconds=retry_in_seconds)
        finally:
            self._settled(task)

    def depth(self) -> dict[str, int]:
        try:
            counts = self.subject_counts()
            prefix = f"{self.subject}.p."
            mine = f"{self.durable}-p"

            async def listing() -> Any:
                return await self._js.consumers_info(self.stream)

            inflight = done = 0
            for consumer in self._run(listing()) or []:
                name = str(getattr(getattr(consumer, "config", None), "durable_name", "") or "")
                name = name or str(getattr(consumer, "name", "") or "")
                if not name.startswith(mine):
                    continue
                inflight += int(getattr(consumer, "num_ack_pending", 0) or 0)
                floor = getattr(consumer, "ack_floor", None)
                done += int(getattr(floor, "consumer_seq", 0) or 0)
            total = sum(n for s, n in counts.items() if s.startswith(prefix))
            legacy = super().depth() if counts.get(self.subject, 0) else None
            if legacy is not None:
                total += legacy[PENDING] + legacy[INFLIGHT]
                inflight += legacy[INFLIGHT]
                done += legacy[DONE]
        except QueueUnavailable:
            raise
        except Exception as exc:
            raise QueueUnavailable(f"could not read JetStream depth: {exc}") from exc
        dead = counts.get(self.dead_subject, 0)
        return {PENDING: max(0, total - inflight), INFLIGHT: inflight, DONE: done, DEAD: dead}

    def partition_depths(self) -> dict[int, int]:
        prefix = f"{self.subject}.p."
        return {
            int(subject[len(prefix) :]): count
            for subject, count in self.subject_counts().items()
            if subject.startswith(prefix) and count
        }
