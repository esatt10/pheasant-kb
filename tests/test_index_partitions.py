from __future__ import annotations

import threading
import time
import uuid

import pytest

from pheasant.persistence import commit_fence
from pheasant.persistence.commit_fence import PARTITIONS
from pheasant.persistence.state_store import StateStore
from pheasant.sync.partitioned_queue import PARTITION_KEY, PartitionedNatsQueue
from pheasant.sync.partitions import (
    SOURCE_PARTITIONS,
    PartitionOwnership,
    assignment,
    fnv1a,
    partition_of,
)
from pheasant.sync.queue import IndexTask, NatsQueue
from tests.conftest import make_nats_queue_settings


@pytest.fixture()
def state():
    store = StateStore()
    try:
        yield store
    finally:
        store.close()


@pytest.fixture()
def queue(state):
    settings = make_nats_queue_settings()
    made = PartitionedNatsQueue(
        settings["nats_servers"],
        stream=settings["nats_stream"],
        subject=settings["nats_subject"],
        durable=settings["nats_durable"],
        state=state,
        kb_id="kb",
    )
    try:
        yield made
    finally:
        made.close()


def _task(source: str, **payload) -> IndexTask:
    return IndexTask(id=f"t-{uuid.uuid4().hex[:8]}", source_id=source, payload=dict(payload))


def test_the_partition_function_is_fnv1a_and_keeps_its_ranges():
    assert fnv1a("") == 0x811C9DC5
    assert fnv1a("a") == 0xE40C292C
    seen = {partition_of("kb", f"source-{i}") for i in range(4000)}
    assert seen <= set(range(SOURCE_PARTITIONS))
    assert len(seen) > SOURCE_PARTITIONS * 0.95
    documents = {partition_of("kb", "huge", f"doc-{i}.md") for i in range(2000)}
    assert documents == set(range(SOURCE_PARTITIONS, PARTITIONS))
    assert len({partition_of("kb", "docs") for _ in range(5)}) == 1


def test_rendezvous_moves_only_what_a_new_member_gains():
    two = assignment(["a", "b"])
    three = assignment(["a", "b", "c"])
    moved = [p for p in range(PARTITIONS) if two[p] != three[p]]
    assert all(three[p] == "c" for p in moved)
    assert 40 < len(moved) < 130
    assert {two[p] for p in range(PARTITIONS)} == {"a", "b"}


def test_a_task_is_published_to_its_partition_and_claimed_with_its_fence(queue, state):
    ownership = PartitionOwnership(state, "indexer-a", busy=queue.busy)
    ownership.step()
    queue.ownership = ownership
    assert len(ownership.held()) == PARTITIONS
    before = commit_fence.issue(state)
    queue.publish(_task("docs"))
    expected = partition_of("kb", "docs")
    assert queue.partition_depths() == {expected: 1}

    task = queue.claim("indexer-a")
    assert task is not None and task.payload[PARTITION_KEY] == expected
    carried = task.payload[commit_fence.PAYLOAD_KEY]
    assert carried["fence"] == ownership.fence(expected).as_dict()
    assert carried["mark"]["seq"] >= before and carried["mark"]["stream_seq"] > 0
    assert queue.busy(expected)
    queue.ack(task)
    assert not queue.busy(expected)
    assert queue.claim("indexer-a") is None


def test_a_stream_made_before_partitioning_gains_their_subjects_and_keeps_its_retention(state):
    settings = make_nats_queue_settings()
    names = dict(
        stream=settings["nats_stream"],
        subject=settings["nats_subject"],
        durable=settings["nats_durable"],
        state=state,
    )
    old = NatsQueue(settings["nats_servers"], **names)
    try:
        old._connect()  # noqa: SLF001 - the stream exactly as a pre-partition region made it
    finally:
        old.close()

    made = PartitionedNatsQueue(settings["nats_servers"], kb_id="kb", **names)
    try:
        made._connect()  # noqa: SLF001

        async def config():
            return (await made._client.jetstream().stream_info(made.stream)).config  # noqa: SLF001

        stream = made._run(config())  # noqa: SLF001
        assert f"{settings['nats_subject']}.p.*" in stream.subjects
        assert "workqueue" in str(stream.retention).lower()

        ownership = PartitionOwnership(state, "indexer-a", busy=made.busy)
        ownership.step()
        made.ownership = ownership
        made.publish(_task("docs"))
        task = made.claim("indexer-a")
        assert task is not None and task.payload[PARTITION_KEY] == partition_of("kb", "docs")
        made.ack(task)
    finally:
        made.close()


def test_an_indexer_claims_only_the_partitions_it_owns(queue, state):
    mine = PartitionOwnership(state, "indexer-a", busy=queue.busy)
    theirs = PartitionOwnership(state, "indexer-b")
    mine.step()
    theirs.step()
    mine.step()
    theirs.step()
    assert mine.held().isdisjoint(theirs.held())
    assert len(mine.held()) + len(theirs.held()) == PARTITIONS
    queue.ownership = mine
    source = next(f"s{i}" for i in range(500) if partition_of("kb", f"s{i}") in theirs.held())
    queue.publish(_task(source))
    assert queue.claim("indexer-a") is None
    queue.ownership = theirs
    claimed = queue.claim("indexer-b")
    assert claimed is not None and claimed.source_id == source
    queue.ack(claimed)


def test_a_dead_members_partitions_are_taken_over_and_its_run_is_fenced(queue, state):
    dead = PartitionOwnership(state, "indexer-dead", lease_seconds=30)
    dead.step()
    queue.ownership = dead
    queue.publish(_task("docs"))
    task = queue.claim("indexer-dead")
    partition = task.payload[PARTITION_KEY]

    state.conn.execute(
        "UPDATE indexer_members SET heartbeat_at='2000-01-01T00:00:00+00:00'"
        " WHERE owner='indexer-dead'"
    )
    state.conn.execute(
        "UPDATE partition_epoch SET updated_at='2000-01-01T00:00:00+00:00'"
        " WHERE owner='indexer-dead'"
    )
    state.conn.commit()
    successor = PartitionOwnership(state, "indexer-next", lease_seconds=30)
    successor.step()
    assert partition in successor.held()
    members = {row["owner"] for row in state.rows("SELECT owner FROM indexer_members")}
    assert "indexer-dead" not in members and "indexer-next" in members
    assert successor.fence(partition).epoch == dead.fence(partition).epoch + 1

    with commit_fence.adopt(task.payload), pytest.raises(commit_fence.FencedOut):
        commit_fence.finish_source(state, "kb", "docs", {"n": 1})
    queue.nack(task, f"RuntimeError: {commit_fence.FencedOut.code}: moved")
    queue.ownership = successor
    again = None
    for _ in range(20):
        again = queue.claim("indexer-next")
        if again is not None:
            break
    assert again is not None and again.source_id == "docs"
    assert again.payload[commit_fence.PAYLOAD_KEY]["fence"]["owner"] == "indexer-next"
    queue.ack(again)


def test_stopping_releases_every_partition_for_the_next_process(state):
    first = PartitionOwnership(state, "indexer-a")
    first.step()
    first.stop()
    assert all(row["owner"] is None for row in commit_fence.owners(state))
    nxt = PartitionOwnership(state, "indexer-b")
    nxt.step()
    assert len(nxt.held()) == PARTITIONS


def test_a_partition_still_running_is_released_only_once_idle(state):
    target = assignment(sorted(["indexer-a", "indexer-b"]))
    moving = next(p for p in range(PARTITIONS) if target[p] == "indexer-b")
    running = {moving}
    a = PartitionOwnership(state, "indexer-a", busy=lambda p: p in running)
    a.step()
    b = PartitionOwnership(state, "indexer-b")
    b.step()
    a.step()
    assert moving not in a.held() and a.fence(moving) is not None
    b.step()
    assert moving not in b.held()
    running.clear()
    a.step()
    b.step()
    assert moving in b.held()


def test_a_workspace_publishes_on_its_own_subjects_and_claims_take_turns(queue, state):
    from pheasant.sync.partitioned_queue import WORKSPACE_KEY

    tokens = {"acme~a": "acme1234", "acme~b": "acme1234", "acme~c": "acme1234"}
    queue.workspace_token = lambda source: tokens.get(source, "")
    ownership = PartitionOwnership(state, "indexer-a", busy=queue.busy)
    ownership.step()
    queue.ownership = ownership
    for source in ("acme~a", "acme~b", "acme~c", "docs"):
        queue.publish(_task(source))
    subjects = set(queue.subject_counts())
    assert any(".w.acme1234.p." in s for s in subjects)
    assert any(s.startswith(f"{queue.subject}.p.") for s in subjects)
    assert queue.workspace_depths() == {"": 1, "acme1234": 3}

    claimed = []
    for _ in range(4):
        task = queue.claim("indexer-a")
        assert task is not None
        claimed.append(task)
    sources = [str(t.source_id) for t in claimed]
    assert "docs" in sources[:2]
    assert all(t.payload.get(WORKSPACE_KEY) == "acme1234" for t in claimed if t.source_id != "docs")
    for task in claimed:
        queue.ack(task)
    assert queue.claim("indexer-a") is None


def _idle_scheduler(queue, handled, stop):
    import contextlib

    from pheasant.sync.lanes import LaneScheduler

    return LaneScheduler(
        queue,
        lambda task: handled.append((str(task.id), time.monotonic())),
        owner="idle",
        lanes=2,
        live_lanes=1,
        buffer=8,
        visibility_seconds=60,
        kb_of=lambda source: "kb",
        stop=stop,
        keepalive=lambda task: contextlib.nullcontext(),
    )


def test_an_idle_indexer_asks_the_broker_a_few_times_a_second_and_wakes_on_a_publish(queue):
    handled: list[tuple[str, float]] = []
    stop = threading.Event()
    runner = threading.Thread(target=_idle_scheduler(queue, handled, stop).run, daemon=True)
    runner.start()
    try:
        time.sleep(1.0)
        before = queue._client.stats["out_msgs"]
        time.sleep(3.0)
        asked = queue._client.stats["out_msgs"] - before
        assert asked <= 6, f"{asked} messages in 3 idle seconds"

        for number in range(3):
            published = time.monotonic()
            task = _task(f"docs-{number}")
            queue.publish(task)
            while len(handled) <= number and time.monotonic() - published < 5:
                time.sleep(0.01)
            assert handled[number][0] == task.id
            assert handled[number][1] - published < 1.0
    finally:
        stop.set()
        runner.join(10)


def test_a_retry_nobody_announces_is_still_claimed(queue):
    handled: list[tuple[str, float]] = []
    stop = threading.Event()
    queue.publish(_task("docs"))
    first = queue.claim("one")
    assert first is not None
    queue.nack(first, "try again", retry_in_seconds=1.5)
    runner = threading.Thread(target=_idle_scheduler(queue, handled, stop).run, daemon=True)
    runner.start()
    try:
        deadline = time.monotonic() + 8
        while not handled and time.monotonic() < deadline:
            time.sleep(0.05)
        assert [task for task, _at in handled] == [first.id]
    finally:
        stop.set()
        runner.join(10)
