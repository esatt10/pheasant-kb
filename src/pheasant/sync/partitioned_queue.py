from __future__ import annotations

import json
import logging
import threading
import time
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
IDLE_POLL_SECONDS = 2.0
CONSUMER_PAGE = 256

PARTITION_KEY = "_partition"
WORKSPACE_KEY = "_workspace"
_WORKSPACE_CACHE_SECONDS = 60.0


class PartitionedNatsQueue(NatsQueue):
    def __init__(self, *args: Any, kb_id: str = "", ownership: Any = None, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.kb_id = kb_id
        self.ownership = ownership
        self._partition_subs: dict[tuple[str, int], Any] = {}
        self._partition_js: Any = None
        self._inflight: dict[tuple[str, int], int] = defaultdict(int)
        self._inflight_lock = threading.Lock()
        self._cursor = 0
        self._cursors: dict[str, int] = {}
        self._workspace_cursor = ""
        self._workspaces: dict[str, tuple[float, str]] = {}
        self._pinned: bool | None = None
        self._published = threading.Event()
        self._listening_to: Any = None

    def partition_subject(self, partition: int, workspace: str = "") -> str:
        if workspace:
            return f"{self.subject}.w.{workspace}.p.{int(partition):03d}"
        return f"{self.subject}.p.{int(partition):03d}"

    def _durable(self, partition: int, workspace: str = "") -> str:
        if workspace:
            return f"{self.durable}-w{workspace}-p{int(partition):03d}"
        return f"{self.durable}-p{int(partition):03d}"

    def _stream_subjects(self) -> list[str]:
        return [*super()._stream_subjects(), f"{self.subject}.p.*", f"{self.subject}.w.*.p.*"]

    def _lane(self, subject: str) -> tuple[str, int] | None:
        plain = f"{self.subject}.p."
        if subject.startswith(plain):
            tail = subject[len(plain) :]
            return ("", int(tail)) if tail.isdigit() else None
        scoped = f"{self.subject}.w."
        if subject.startswith(scoped):
            workspace, _, tail = subject[len(scoped) :].partition(".p.")
            if workspace and tail.isdigit():
                return (workspace, int(tail))
        return None

    def workspace_token(self, source: str) -> str:
        from pheasant.persistence import workspace_rls, workspace_scope

        if "~" not in source:
            return ""
        kb = source.split("~", 1)[0]
        now = time.monotonic()
        hit = self._workspaces.get(kb)
        if hit is not None and now - hit[0] < _WORKSPACE_CACHE_SECONDS:
            return hit[1]
        default = workspace_scope.REGION.default_workspace or self.kb_id
        workspace = default
        if self.state is not None:
            workspace = workspace_rls.workspace_of_kb(self.state, kb, default)
        token = workspace_scope.token(workspace)
        self._workspaces[kb] = (now, token)
        return token

    def _publish_subject(self, task: IndexTask) -> str:
        partition = task_partition(task, self.kb_id)
        task.payload[PARTITION_KEY] = partition
        workspace = self.workspace_token(str(task.source_id))
        if workspace:
            task.payload[WORKSPACE_KEY] = workspace
        return self.partition_subject(partition, workspace)

    def pins(self) -> bool:
        if self._pinned is None:
            self._connect()
            version = getattr(self._client, "connected_server_version", None)
            major = int(getattr(version, "major", 0) or 0)
            minor = int(getattr(version, "minor", 0) or 0)
            self._pinned = (major, minor) >= (2, 11)
        return bool(self._pinned)

    def _partition_sub(self, partition: int, workspace: str = "") -> Any:
        js = self._connect()
        key = (workspace, int(partition))
        with self._loop_lock:
            if js is not self._partition_js:
                self._partition_subs = {}
                self._partition_js = js
            if key in self._partition_subs:
                return self._partition_subs[key]
            pinned = self.pins()
            subject = self.partition_subject(partition, workspace)
            durable = self._durable(partition, workspace)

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

            self._partition_subs[key] = self._run(subscribe())
            return self._partition_subs[key]

    def release(self, partitions: list[int]) -> None:
        if not partitions or not self.pins():
            return
        client = self._client
        wanted = {int(p) for p in partitions}
        lanes = {("", p) for p in wanted}
        lanes |= {key for key in self._partition_subs if key[1] in wanted}

        async def unpin() -> None:
            for workspace, partition in sorted(lanes):
                consumer = self._durable(partition, workspace)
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
                self.release(sorted({p for _w, p in self._partition_subs}))
            except Exception:  # noqa: BLE001 - the pin expires on its own
                logger.debug("could not unpin on close", exc_info=True)
        super().close()

    def _listen(self) -> bool:
        self._connect()
        client = self._client
        if client is self._listening_to:
            return False

        async def arrived(_message: Any) -> None:
            self._published.set()

        async def subscribe() -> None:
            await client.subscribe(self.subject, cb=arrived)
            await client.subscribe(f"{self.subject}.>", cb=arrived)
            await client.flush()

        self._run(subscribe())
        self._listening_to = client
        return True

    def wait_for_work(self, stop: threading.Event) -> None:
        if self._listen():
            return
        deadline = time.monotonic() + IDLE_POLL_SECONDS
        while not stop.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0 or self._published.wait(min(remaining, 0.5)):
                return

    def subject_counts(self) -> dict[str, int]:
        js = self._connect()

        async def info() -> Any:
            return await js.stream_info(self.stream, subjects_filter=">")

        state = getattr(self._run(info()), "state", None)
        return {str(k): int(v) for k, v in (getattr(state, "subjects", None) or {}).items()}

    def busy(self, partition: int) -> bool:
        with self._inflight_lock:
            return any(
                count > 0 for (_w, p), count in self._inflight.items() if p == int(partition)
            )

    def claim(
        self, owner: str, *, visibility_seconds: float = DEFAULT_VISIBILITY_SECONDS
    ) -> IndexTask | None:
        self._published.clear()
        held = self.ownership.held() if self.ownership is not None else None
        counts = self.subject_counts()
        waiting: dict[str, list[int]] = {}
        for subject, count in counts.items():
            lane = self._lane(subject)
            if lane is None:
                continue
            workspace, partition = lane
            if held is not None and partition not in held:
                continue
            with self._inflight_lock:
                ours = self._inflight.get(lane, 0)
            if count > ours:
                waiting.setdefault(workspace, []).append(partition)
        if waiting:
            order = sorted(waiting)
            first = next((i for i, w in enumerate(order) if w > self._workspace_cursor), 0)
            if len(order) == 1:
                first = 0
            for workspace in order[first:] + order[:first]:
                partitions = sorted(waiting[workspace])
                cursor = self._cursors.get(workspace, 0)
                start = next((i for i, p in enumerate(partitions) if p >= cursor), 0)
                for partition in partitions[start:] + partitions[:start]:
                    task = self._claim_from(partition, workspace)
                    if task is not None:
                        self._cursors[workspace] = partition + 1
                        self._cursor = partition + 1
                        self._workspace_cursor = workspace
                        return task
        if counts.get(self.subject, 0) and (held is None or 0 in held):
            return self._claim_legacy(owner, visibility_seconds)
        return None

    def _claim_from(self, partition: int, workspace: str = "") -> IndexTask | None:
        subscription = self._partition_sub(partition, workspace)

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
            task = self._task(message, partition, workspace)
            if task.attempts > task.max_attempts:
                self.nack(task, "exceeded max_attempts before running")
                continue
            fence = self.ownership.fence(partition) if self.ownership is not None else None
            if self.ownership is not None and fence is None:
                self._run(message.nak(delay=0))
                self._done(partition, workspace)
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

    def _task(self, message: Any, partition: int, workspace: str = "") -> IndexTask:
        raw = json.loads(message.data.decode("utf-8"))
        with self._inflight_lock:
            self._inflight[(workspace, partition)] += 1
        payload = dict(raw.get("payload") or {})
        payload[PARTITION_KEY] = partition
        if workspace:
            payload[WORKSPACE_KEY] = workspace
        else:
            payload.pop(WORKSPACE_KEY, None)
        return IndexTask(
            id=str(raw.get("id") or uuid.uuid4().hex),
            source_id=str(raw["source"]),
            mode=str(raw.get("mode") or "incremental"),
            payload=payload,
            attempts=int(message.metadata.num_delivered or 1),
            max_attempts=int(raw.get("max_attempts") or DEFAULT_MAX_ATTEMPTS),
            handle=message,
        )

    def _done(self, partition: int, workspace: str = "") -> None:
        key = (workspace, int(partition))
        with self._inflight_lock:
            if self._inflight.get(key, 0) > 0:
                self._inflight[key] -= 1

    def _settled(self, task: IndexTask) -> None:
        payload = task.payload or {}
        partition = int(payload.get(PARTITION_KEY, -1))
        if partition >= 0:
            self._done(partition, str(payload.get(WORKSPACE_KEY) or ""))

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
            mine = (f"{self.durable}-p", f"{self.durable}-w")

            async def listing() -> list[Any]:
                found: list[Any] = []
                while True:
                    page = await self._js.consumers_info(self.stream, offset=len(found))
                    found.extend(page or [])
                    if len(page or []) < CONSUMER_PAGE:
                        return found

            inflight = done = 0
            for consumer in self._run(listing()):
                name = str(getattr(getattr(consumer, "config", None), "durable_name", "") or "")
                name = name or str(getattr(consumer, "name", "") or "")
                if not name.startswith(mine):
                    continue
                inflight += int(getattr(consumer, "num_ack_pending", 0) or 0)
                floor = getattr(consumer, "ack_floor", None)
                done += int(getattr(floor, "consumer_seq", 0) or 0)
            total = sum(n for s, n in counts.items() if self._lane(s) is not None)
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
        depths: dict[int, int] = defaultdict(int)
        for subject, count in self.subject_counts().items():
            lane = self._lane(subject)
            if lane is not None and count:
                depths[lane[1]] += count
        return dict(depths)

    def workspace_depths(self) -> dict[str, int]:
        depths: dict[str, int] = defaultdict(int)
        for subject, count in self.subject_counts().items():
            lane = self._lane(subject)
            if lane is not None and count:
                depths[lane[0]] += count
        return dict(depths)
