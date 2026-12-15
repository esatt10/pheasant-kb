"""Index work in 256 partitions, each owned by one indexer at a time.

**Which partition.** A task's partition is a hash of its knowledge base and
source (FNV-1a, the function NATS's own ``partition()`` subject transform
uses), so every task of a source lands in one partition and is applied in
order by one owner. 256 is fixed; partitions 0-239 take sources, 240-255 are
reserved for document-scoped work of a very large source (a task whose
payload sets ``large_source`` and ``partition_document``; `partition_of`'s
``document``), so its per-document tasks can spread instead of queueing behind
its syncs. Nothing publishes such a task yet: the range is held so adding one
moves no existing source. Whole-source syncs stay in the source's own
partition, and the source's write lease still keeps two writers off one
source. To grow, double: a key in bucket b moves to b or b + N, one bucket
drained and fenced at a time.

The publisher computes the partition rather than a stream transform because
the fence needs it too: a claim records the partition's epoch, and a commit
is checked against it (`persistence/commit_fence.py`).

**Who owns it.** Every indexer heartbeats a row in ``indexer_members``.
Partitions are assigned to the live members by rendezvous hashing, so a
member joining or leaving moves only the partitions it gains or loses --
whole partitions, never part of one. A member takes a partition only when it
is free or its owner's heartbeat lapsed, bumping the epoch as it does; a
member that is no longer a partition's target stops claiming from it, lets
what it is running finish, and releases it. A process that stops releases
everything, so a restart does not wait out a lease.

On NATS 2.11+ each partition's consumer is a ``pinned_client`` priority group,
so the broker also delivers a partition to one client at a time. The epoch is
the authority either way: a pinned client that was fenced cannot commit.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import commit_fence
from pheasant.persistence.commit_fence import PARTITIONS, Fence

logger = logging.getLogger(__name__)

#: Partitions 0..SOURCE_PARTITIONS-1 take sources; the rest are reserved.
SOURCE_PARTITIONS = 240
RESERVED = range(SOURCE_PARTITIONS, PARTITIONS)

#: How often a member heartbeats and rebalances, and when it is presumed dead.
HEARTBEAT_SECONDS = 5.0
LEASE_SECONDS = 30.0
#: Leases a member may be silent before its row is forgotten.
PRUNE_LEASES = 10


def fnv1a(text: str) -> int:
    """32-bit FNV-1a, as NATS's ``partition()`` transform hashes a token."""

    value = 0x811C9DC5
    for byte in text.encode("utf-8"):
        value ^= byte
        value = (value * 0x01000193) & 0xFFFFFFFF
    return value


def partition_of(kb_id: str, source_id: str, document: str | None = None) -> int:
    """The partition a task belongs to.

    ``document`` is given only for document-scoped work of a source large
    enough to split; everything else hashes by source alone.
    """

    if document:
        return SOURCE_PARTITIONS + fnv1a(f"{kb_id}\0{source_id}\0{document}") % len(RESERVED)
    return fnv1a(f"{kb_id}\0{source_id}") % SOURCE_PARTITIONS


def task_partition(task: Any, default_kb: str) -> int:
    """The partition for a queued task, from its source and payload."""

    payload = getattr(task, "payload", None) or {}
    kb = str(payload.get("knowledge_base_id") or payload.get("kb_id") or default_kb)
    document = payload.get("partition_document") if payload.get("large_source") else None
    return partition_of(kb, str(task.source_id), document)


def _weight(owner: str, partition: int) -> int:
    digest = hashlib.blake2b(f"{owner}\0{partition}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big")


def assignment(members: list[str]) -> dict[int, str]:
    """Each partition's target owner among ``members`` (rendezvous hashing)."""

    if not members:
        return {}
    return {p: max(members, key=lambda owner: _weight(owner, p)) for p in range(PARTITIONS)}


def _now() -> datetime:
    return datetime.now(UTC)


def stale(stamp: Any, now: datetime, seconds: float) -> bool:
    """Whether a heartbeat stamp is older than ``seconds`` (or missing)."""

    if not stamp:
        return True
    try:
        when = datetime.fromisoformat(str(stamp))
    except ValueError:
        return True
    return (now - when) > timedelta(seconds=seconds)


class PartitionOwnership:
    """This indexer's share of the partitions, kept current on a thread.

    ``busy(partition)`` says whether a task of that partition is running here,
    so a partition handed to another member is released only once it is idle:
    drain, then fence.
    """

    def __init__(
        self,
        state: Any,
        owner: str | None = None,
        *,
        heartbeat_seconds: float = HEARTBEAT_SECONDS,
        lease_seconds: float = LEASE_SECONDS,
        busy: Callable[[int], bool] | None = None,
        on_release: Callable[[list[int]], None] | None = None,
    ) -> None:
        self.state = state
        self.owner = owner or f"indexer-{uuid.uuid4().hex[:12]}"
        self.heartbeat_seconds = float(heartbeat_seconds)
        self.lease_seconds = float(lease_seconds)
        self.busy = busy or (lambda _partition: False)
        #: Told which partitions were released, so the broker can unpin them.
        self.on_release = on_release
        self._held: dict[int, Fence] = {}
        self._releasing: set[int] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at = _now().isoformat()

    # -- what the queue asks -------------------------------------------

    def held(self) -> set[int]:
        """Partitions this member may claim from now (not those it is handing off)."""

        with self._lock:
            return set(self._held) - self._releasing

    def fence(self, partition: int) -> Fence | None:
        with self._lock:
            return self._held.get(partition)

    # -- the loop --------------------------------------------------------

    def start(self) -> None:
        self.step()
        self._thread = threading.Thread(target=self._run, name="pheasant-partitions", daemon=True)
        self._thread.start()

    def stop(self, *, release: bool = True) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.heartbeat_seconds * 2)
        if release:
            with self._lock:
                fences = list(self._held.values())
                self._held.clear()
            try:
                commit_fence.release(self.state, fences)
                self._released([fence.partition for fence in fences])
                self.state.conn.execute("DELETE FROM indexer_members WHERE owner=?", (self.owner,))
                self.state.conn.commit()
            except Exception:  # noqa: BLE001 - a successor waits out the lease instead
                logger.warning("could not release index partitions on stop", exc_info=True)

    def _released(self, partitions: list[int]) -> None:
        if self.on_release is None or not partitions:
            return
        try:
            self.on_release(partitions)
        except Exception:  # noqa: BLE001 - an unpin is a speed-up, never required
            logger.debug("could not announce released partitions", exc_info=True)

    def _run(self) -> None:
        failures = 0
        while not self._stop.wait(self.heartbeat_seconds):
            try:
                self.step()
                failures = 0
            except Exception:  # noqa: BLE001 - a missed beat is retried, never fatal
                failures += 1
                if failures == 1 or failures % 6 == 0:
                    logger.warning("partition ownership step failed", exc_info=True)

    def step(self) -> dict[str, Any]:
        """Heartbeat, drop what was lost, release what moved, take what is due."""

        now = _now()
        self.state.conn.execute(
            "INSERT INTO indexer_members(owner,started_at,heartbeat_at) VALUES(?,?,?)"
            " ON CONFLICT(owner) DO UPDATE SET heartbeat_at=excluded.heartbeat_at",
            (self.owner, self._started_at, now.isoformat()),
        )
        # Every restart is a new owner, and a killed one releases nothing: forget
        # members silent for ten leases, so the table is the live fleet.
        self.state.conn.execute(
            "DELETE FROM indexer_members WHERE heartbeat_at < ?",
            ((now - timedelta(seconds=self.lease_seconds * PRUNE_LEASES)).isoformat(),),
        )
        self.state.conn.commit()
        with self._lock:
            mine = list(self._held.values())
        for partition in commit_fence.renew(self.state, mine):
            logger.warning("index partition %d was taken over; no longer claiming it", partition)
            with self._lock:
                self._held.pop(partition, None)
                self._releasing.discard(partition)
        members = sorted(
            str(row["owner"])
            for row in self.state.rows("SELECT owner, heartbeat_at FROM indexer_members")
            if not stale(row["heartbeat_at"], now, self.lease_seconds)
        )
        if self.owner not in members:
            members = sorted({*members, self.owner})
        target = assignment(members)
        rows = {row["partition"]: row for row in commit_fence.owners(self.state)}
        released, taken = [], []
        for partition, fence in list(self._held.items()):
            if target.get(partition) == self.owner:
                continue
            with self._lock:
                self._releasing.add(partition)
            if not self.busy(partition):
                released.append(fence)
        if released:
            commit_fence.release(self.state, released)
            with self._lock:
                for fence in released:
                    self._held.pop(fence.partition, None)
                    self._releasing.discard(fence.partition)
            self._released([fence.partition for fence in released])
        for partition, owner in target.items():
            if owner != self.owner or partition in self._held:
                continue
            row = rows.get(partition)
            current = row["owner"] if row else None
            if current and current != self.owner and current in members:
                if not stale(row["updated_at"], now, self.lease_seconds):
                    continue  # its live owner hands it over when idle
            taken.append(partition)
        if taken:
            fences = commit_fence.take_over_many(self.state, taken, self.owner)
            with self._lock:
                for fence in fences:
                    self._held[fence.partition] = fence
            logger.info(
                "took %d index partition(s) as %s (%d member(s))",
                len(taken),
                self.owner,
                len(members),
            )
        return {
            "owner": self.owner,
            "members": members,
            "held": len(self._held),
            "taken": len(taken),
            "released": len(released),
        }
