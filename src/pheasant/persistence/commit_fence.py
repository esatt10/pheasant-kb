from __future__ import annotations

import contextvars
import hashlib
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

PARTITIONS = 256
FULL_RESUME_SCOPE = "source:{name}:full_sync_phase"

FENCE_SCHEMA = """
-- Who may commit each index partition, and under which epoch
-- (`persistence/commit_fence.py`).
CREATE TABLE IF NOT EXISTS partition_epoch (
  partition INTEGER PRIMARY KEY,
  epoch BIGINT NOT NULL DEFAULT 0,
  owner TEXT,
  updated_at TEXT NOT NULL
);
-- The newest write each source has made visible.
CREATE TABLE IF NOT EXISTS source_watermark (
  kb_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  seq BIGINT NOT NULL DEFAULT 0,
  stream_seq BIGINT NOT NULL DEFAULT 0,
  lance_version BIGINT,
  committed_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, source_id)
);
CREATE SEQUENCE IF NOT EXISTS pheasant_write_seq;
CREATE TABLE IF NOT EXISTS artifact_receipts (
  kb_id TEXT NOT NULL,
  revision TEXT NOT NULL,
  seq BIGINT NOT NULL,
  subject TEXT NOT NULL,
  target TEXT NOT NULL,
  artifact_id TEXT NOT NULL,
  digest TEXT,
  outcome TEXT NOT NULL,
  lance_version BIGINT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, revision)
);
CREATE INDEX IF NOT EXISTS idx_artifact_receipts_target ON artifact_receipts(kb_id,target);
-- A commit made visible before its cross-source links were drawn, until
-- they are (`persistence/reconcile_outbox.py`).
CREATE TABLE IF NOT EXISTS reconcile_outbox (
  kb_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  seq BIGINT NOT NULL,
  partition INTEGER NOT NULL,
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  done_at TEXT,
  kind TEXT NOT NULL DEFAULT 'links',
  PRIMARY KEY (kb_id, source_id, seq)
);
-- Every indexer that can own index partitions (`sync/partitions.py`).
CREATE TABLE IF NOT EXISTS indexer_members (
  owner TEXT PRIMARY KEY,
  started_at TEXT NOT NULL,
  heartbeat_at TEXT NOT NULL
);
"""

REQUIRED_COLUMNS = {
    "partition_epoch": "updated_at",
    "source_watermark": "lance_version",
    "graph_generations": "source_seqs",
    "indexer_members": "heartbeat_at",
    "reconcile_outbox": "kind",
    "artifact_receipts": "outcome",
}


def migrate(state: Any) -> None:
    columns = state.backend.table_columns("graph_generations")
    if columns and "source_seqs" not in columns:
        state.conn.execute("ALTER TABLE graph_generations ADD COLUMN source_seqs TEXT")
    columns = state.backend.table_columns("reconcile_outbox")
    if columns and "kind" not in columns:
        state.conn.execute(
            "ALTER TABLE reconcile_outbox ADD COLUMN kind TEXT NOT NULL DEFAULT 'links'"
        )


class StaleGraphInput(RuntimeError): ...


LINK_INPUT: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar(
    "link_input", default=None
)


def graph_input_version(state: Any, kb_id: str) -> str:
    from pheasant.persistence.graph_codec import _digest

    rows = state.rows(
        "SELECT node_fold, edge_fold, nodes, edges FROM graph_generations WHERE kb_id=?",
        (kb_id,),
    )
    if not rows:
        return ""
    row = rows[0]
    return _digest(*(str(row[k]) for k in ("node_fold", "edge_fold", "nodes", "edges")))[:16]


class FencedOut(RuntimeError):
    code = "PARTITION_FENCED"


@dataclass(frozen=True)
class Fence:
    partition: int
    epoch: int
    owner: str

    def as_dict(self) -> dict[str, Any]:
        return {"partition": self.partition, "epoch": self.epoch, "owner": self.owner}


@dataclass(frozen=True)
class Mark:
    seq: int
    stream_seq: int = 0

    def as_dict(self) -> dict[str, int]:
        return {"seq": self.seq, "stream_seq": self.stream_seq}


FENCE: contextvars.ContextVar[Fence | None] = contextvars.ContextVar(
    "pheasant_commit_fence", default=None
)
MARK: contextvars.ContextVar[Mark | None] = contextvars.ContextVar(
    "pheasant_commit_mark", default=None
)

PAYLOAD_KEY = "_commit"


def stamp(payload: dict[str, Any], fence: Fence | None, mark: Mark | None) -> None:
    payload[PAYLOAD_KEY] = {
        "fence": fence.as_dict() if fence else None,
        "mark": mark.as_dict() if mark else None,
    }


@contextmanager
def adopt(payload: dict[str, Any] | None) -> Iterator[None]:
    carried = (payload or {}).get(PAYLOAD_KEY) or {}
    fence = carried.get("fence")
    mark = carried.get("mark")
    tokens = (
        FENCE.set(
            Fence(int(fence["partition"]), int(fence["epoch"]), str(fence["owner"]))
            if fence
            else None
        ),
        MARK.set(Mark(int(mark["seq"]), int(mark.get("stream_seq") or 0)) if mark else None),
    )
    try:
        yield
    finally:
        MARK.reset(tokens[1])
        FENCE.reset(tokens[0])


@contextmanager
def source_pass(state: Any) -> Iterator[None]:
    if MARK.get() is not None:
        yield
        return
    token = MARK.set(Mark(current_seq(state)))
    try:
        yield
    finally:
        MARK.reset(token)


def take_over(state: Any, partition: int, owner: str) -> Fence:
    with state.conn:
        row = state.conn.execute(
            "INSERT INTO partition_epoch(partition,epoch,owner,updated_at) VALUES(?,1,?,?)"
            " ON CONFLICT(partition) DO UPDATE SET epoch=partition_epoch.epoch+1,"
            " owner=excluded.owner, updated_at=excluded.updated_at RETURNING epoch",
            (int(partition), owner, _now()),
        ).fetchone()
    return Fence(int(partition), int(row["epoch"]), owner)


def take_over_many(state: Any, partitions: list[int], owner: str) -> list[Fence]:
    if not partitions:
        return []
    now = _now()
    taken: list[Fence] = []
    with state.conn:
        for row in state.conn.execute(
            "INSERT INTO partition_epoch(partition,epoch,owner,updated_at)"
            " SELECT p, 1, ?, ? FROM unnest(?::int[]) AS p"
            " ON CONFLICT(partition) DO UPDATE SET epoch=partition_epoch.epoch+1,"
            " owner=excluded.owner, updated_at=excluded.updated_at RETURNING partition, epoch",
            (owner, now, [int(p) for p in partitions]),
        ):
            taken.append(Fence(int(row["partition"]), int(row["epoch"]), owner))
    return sorted(taken, key=lambda fence: fence.partition)


def renew(state: Any, fences: list[Fence]) -> list[int]:
    if not fences:
        return []
    owner = fences[0].owner
    with state.conn:
        kept = {
            (int(row["partition"]), int(row["epoch"]))
            for row in state.conn.execute(
                "UPDATE partition_epoch SET updated_at=? WHERE owner=? AND partition = ANY(?)"
                " RETURNING partition, epoch",
                (_now(), owner, [fence.partition for fence in fences]),
            )
        }
    return [fence.partition for fence in fences if (fence.partition, fence.epoch) not in kept]


def release(state: Any, fences: list[Fence]) -> None:
    if not fences:
        return
    with state.conn:
        state.conn.execute(
            "UPDATE partition_epoch SET owner=NULL, updated_at=? WHERE owner=?"
            " AND partition = ANY(?)",
            (_now(), fences[0].owner, [fence.partition for fence in fences]),
        )


def owners(state: Any) -> list[dict[str, Any]]:
    return [
        {
            "partition": int(row["partition"]),
            "epoch": int(row["epoch"]),
            "owner": row["owner"],
            "updated_at": row["updated_at"],
        }
        for row in state.rows(
            "SELECT partition, epoch, owner, updated_at FROM partition_epoch ORDER BY partition"
        )
    ]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def issue(state: Any) -> int:
    rows = state.rows("SELECT nextval('pheasant_write_seq') AS seq")
    return int(rows[0]["seq"])


def current_seq(state: Any) -> int:
    try:
        rows = state.rows("SELECT last_value, is_called FROM pheasant_write_seq")
    except Exception:  # noqa: BLE001 - a region before the migration has issued none
        logger.debug("write sequence unavailable", exc_info=True)
        return 0
    if not rows or not rows[0]["is_called"]:
        return 0
    return int(rows[0]["last_value"])


def check(state: Any) -> None:
    fence = FENCE.get()
    if fence is None:
        return
    rows = state.rows(
        "SELECT epoch, owner FROM partition_epoch WHERE partition=? FOR SHARE",
        (fence.partition,),
    )
    epoch = int(rows[0]["epoch"]) if rows else 0
    if epoch != fence.epoch:
        owner = rows[0]["owner"] if rows else None
        raise FencedOut(
            f"{FencedOut.code}: partition {fence.partition} is at epoch {epoch} (owner {owner}); "
            f"this writer claimed it at epoch {fence.epoch} as {fence.owner}"
        )


def advance(
    state: Any,
    kb_id: str,
    source_id: str,
    *,
    seq: int,
    stream_seq: int = 0,
    lance_version: int | None = None,
) -> None:
    now = _now()
    state.conn.execute(
        "INSERT INTO source_watermark(kb_id,source_id,seq,stream_seq,lance_version,committed_at)"
        " VALUES(?,?,?,?,?,?) ON CONFLICT(kb_id,source_id) DO UPDATE SET"
        " seq=GREATEST(source_watermark.seq, excluded.seq),"
        " stream_seq=GREATEST(source_watermark.stream_seq, excluded.stream_seq),"
        " lance_version=COALESCE(GREATEST(source_watermark.lance_version,"
        " excluded.lance_version), source_watermark.lance_version, excluded.lance_version),"
        " committed_at=excluded.committed_at",
        (kb_id, source_id, int(seq), int(stream_seq), lance_version, now),
    )
    state.conn.execute(
        "UPDATE graph_generations SET source_seqs=jsonb_set(COALESCE(source_seqs,'{}')::jsonb,"
        " ARRAY[?]::text[], to_jsonb(GREATEST(COALESCE((source_seqs::jsonb->>?)::bigint, 0),"
        " ?::bigint)))::text WHERE kb_id=?",
        (source_id, source_id, int(seq), kb_id),
    )


def finish_source(
    state: Any,
    kb_id: str,
    source_id: str,
    manifest: dict[str, Any],
    *,
    lance_version: int | None = None,
    visible: bool = True,
    outbox: dict[str, Any] | None = None,
) -> int | None:
    mark = MARK.get() if visible else None
    encoded = json.dumps(manifest, sort_keys=True, default=str)
    if outbox is not None:
        outbox = {**outbox, "manifest_sha256": hashlib.sha256(encoded.encode()).hexdigest()}
    with state.conn:
        check(state)
        state.conn.execute(
            "INSERT INTO manifests(source_name,payload_json,updated_at) VALUES(?,?,?)"
            " ON CONFLICT(source_name) DO UPDATE SET payload_json=excluded.payload_json,"
            " updated_at=excluded.updated_at",
            (source_id, encoded, _now()),
        )
        if mark is not None:
            advance(
                state,
                kb_id,
                source_id,
                seq=mark.seq,
                stream_seq=mark.stream_seq,
                lance_version=lance_version,
            )
        if outbox is not None:
            from pheasant.persistence import reconcile_outbox

            if outbox.get("mode") == "full":
                state.conn.execute(
                    "DELETE FROM sync_fingerprints WHERE scope=?",
                    (FULL_RESUME_SCOPE.format(name=source_id),),
                )
            return reconcile_outbox.enqueue(state, kb_id, source_id, mark, outbox)
    return None


def lance_version(vectors: Any) -> int | None:
    store = getattr(vectors, "store", vectors)
    version = getattr(store, "version", None)
    if not callable(version):
        return None
    try:
        return version()
    except Exception:  # noqa: BLE001 - a version is a hint, never a commit failure
        logger.debug("vector table version unavailable", exc_info=True)
        return None


def watermark(state: Any, kb_id: str, source_id: str) -> dict[str, Any] | None:
    rows = state.rows(
        "SELECT seq, stream_seq, lance_version, committed_at FROM source_watermark"
        " WHERE kb_id=? AND source_id=?",
        (kb_id, source_id),
    )
    if not rows:
        return None
    row = rows[0]
    return {
        "seq": int(row["seq"]),
        "stream_seq": int(row["stream_seq"] or 0),
        "lance_version": None if row["lance_version"] is None else int(row["lance_version"]),
        "committed_at": row["committed_at"],
    }


def watermarks(state: Any, kb_id: str) -> dict[str, dict[str, Any]]:
    return {
        str(row["source_id"]): {
            "seq": int(row["seq"]),
            "stream_seq": int(row["stream_seq"] or 0),
            "lance_version": None if row["lance_version"] is None else int(row["lance_version"]),
            "committed_at": row["committed_at"],
        }
        for row in state.rows(
            "SELECT source_id, seq, stream_seq, lance_version, committed_at"
            " FROM source_watermark WHERE kb_id=?",
            (kb_id,),
        )
    }
