from __future__ import annotations

import json
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import batches

SCHEMA = """
-- One row per change, written in the change's own transaction
-- (`persistence/change_events.py`). `seq` orders a page. A cursor is `(txid, seq)` below
-- the oldest transaction still open, so a change saved late is not skipped.
CREATE TABLE IF NOT EXISTS change_events (
  seq BIGINT GENERATED ALWAYS AS IDENTITY,
  id TEXT PRIMARY KEY,
  kb_id TEXT,
  source_id TEXT,
  kind TEXT NOT NULL,
  item_id TEXT NOT NULL,
  version TEXT NOT NULL DEFAULT '',
  previous TEXT NOT NULL DEFAULT '',
  sync_event TEXT,
  cause_json TEXT NOT NULL DEFAULT '{}',
  payload_json TEXT NOT NULL DEFAULT '{}',
  recorded_at TEXT NOT NULL,
  txid BIGINT NOT NULL DEFAULT txid_current()
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_change_events_seq ON change_events(seq);
CREATE INDEX IF NOT EXISTS idx_change_events_settled ON change_events(txid, seq);
CREATE INDEX IF NOT EXISTS idx_change_events_recorded ON change_events(recorded_at);
CREATE INDEX IF NOT EXISTS idx_change_events_item ON change_events(item_id, seq);
CREATE INDEX IF NOT EXISTS idx_change_events_unannounced
  ON change_events(source_id) WHERE sync_event IS NULL;
CREATE INDEX IF NOT EXISTS idx_change_events_sync ON change_events(sync_event);
-- What each reader did with each event. No row: not handed over yet.
CREATE TABLE IF NOT EXISTS change_acks (
  consumer TEXT NOT NULL,
  event_id TEXT NOT NULL,
  state TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  next_at TEXT,
  error TEXT,
  acked_at TEXT NOT NULL,
  PRIMARY KEY (consumer, event_id)
);
CREATE INDEX IF NOT EXISTS idx_change_acks_at ON change_acks(acked_at);
"""

REQUIRED_COLUMNS = {"change_events": "txid", "change_acks": "next_at"}

ADDED, CHANGED, REMOVED = "document.added", "document.changed", "document.removed"
NOTICE, WATCH, GAP = "watch.notice", "watch.changed", "gap.updated"
CONFLICT, DRAFT, DUE = "conflict.found", "draft.stale", "schedule.due"
PREPARED = "prepared.ready"
WIKI = "wiki.page"
SYNC_FAILED, SYNC_RECOVERED = "sync.failed", "sync.recovered"
PAYLOAD_KEY, CAUSE_ENV = "caused_by", "PHEASANT_CAUSED_BY"
DONE, RETRY, SET_ASIDE = "done", "retry", "set_aside"
UNTRACKED_TYPE = "memory_record"
RETRY_SECONDS = (60, 300)
COLUMNS = (
    *("id", "source_id", "kind", "item_id", "version", "previous"),
    *("cause_json", "recorded_at"),
)


@dataclass(frozen=True)
class Cause:
    root: str
    depth: int = 1
    agent: str = ""
    person: str = ""
    job: str = ""
    chain: str = ""

    def after(self, name: str) -> str:
        return " ".join(dict.fromkeys([*self.chain.split(), name]))


_CAUSE: ContextVar[Cause | None] = ContextVar("pheasant_change_cause", default=None)


@contextmanager
def caused_by(cause: Cause | None) -> Iterator[None]:
    token = _CAUSE.set(cause)
    try:
        yield
    finally:
        _CAUSE.reset(token)


def current_cause() -> Cause | None:
    return _CAUSE.get()


def carried(value: Any) -> Cause | None:
    known = Cause.__dataclass_fields__
    if not isinstance(value, dict) or not value.get("root"):
        return None
    return Cause(**{name: value[name] for name in known if name in value})


def stamp_cause(payload: dict[str, Any]) -> dict[str, Any]:
    cause = _CAUSE.get()
    if cause is not None and PAYLOAD_KEY not in payload:
        payload[PAYLOAD_KEY] = asdict(cause)
    return payload


def child_env() -> dict[str, str]:
    cause = _CAUSE.get()
    return {CAUSE_ENV: json.dumps(asdict(cause))} if cause is not None else {}


def from_env() -> Cause | None:
    import os

    try:
        return carried(json.loads(os.environ.get(CAUSE_ENV) or "null"))
    except ValueError:
        return None


def _now() -> str:
    return datetime.now(UTC).isoformat()


def new_id() -> str:
    return f"ev-{uuid.uuid4().hex}"


def _cause_json() -> str:
    cause = _CAUSE.get() or from_env()
    return "{}" if cause is None else json.dumps(asdict(cause))


def record(
    store: Any,
    kind: str,
    item_id: str,
    *,
    version: str = "",
    previous: str = "",
    kb_id: str | None = None,
    source_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> str:
    event_id = new_id()
    store.conn.execute(
        "INSERT INTO change_events(id, kb_id, source_id, kind, item_id, version, previous, "
        "cause_json, payload_json, recorded_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            event_id,
            kb_id,
            source_id,
            kind,
            item_id,
            version,
            previous,
            _cause_json(),
            json.dumps(payload or {}, default=str),
            _now(),
        ),
    )
    return event_id


def noticed(store: Any, rows: Sequence[Sequence[Any]]) -> None:
    for notice_id, kb_id, principal, *_rest in rows:
        record(store, NOTICE, str(notice_id), kb_id=kb_id, payload={"person": principal})


def documents(store: Any, rows: Sequence[tuple[str, str, str, str, str]]) -> None:
    if not rows:
        return
    now, cause = _now(), _cause_json()
    batches.bulk(
        store.conn, "change_events", COLUMNS, [(new_id(), *row, cause, now) for row in rows]
    )


def held(store: Any, artifacts: Sequence[dict[str, Any]], *, fresh: bool) -> dict[str, str]:
    ids = [str(artifact["id"]) for artifact in artifacts]
    table, key, where = (
        ("document_versions", "artifact_id", " AND staged=1") if fresh else ("artifacts", "id", "")
    )
    return {
        str(row["id"]): str(row["sha256"] or "")
        for row in store.rows(
            f"SELECT {key} AS id, sha256 FROM {table} WHERE {key} = ANY(?::text[]){where}", (ids,)
        )
    }


def indexed(store: Any, artifacts: Sequence[dict[str, Any]], before: dict[str, str]) -> None:
    documents(
        store,
        [
            (
                str(artifact["source_id"]),
                CHANGED if str(artifact["id"]) in before else ADDED,
                str(artifact["id"]),
                str(artifact.get("sha256") or ""),
                before.get(str(artifact["id"]), ""),
            )
            for artifact in artifacts
            if artifact.get("type") != UNTRACKED_TYPE
            and before.get(str(artifact["id"])) != str(artifact.get("sha256") or "")
        ],
    )


def removed(store: Any, artifact_ids: Sequence[str]) -> None:
    rows = store.rows(
        "SELECT id, source_id, sha256 FROM artifacts WHERE id = ANY(?::text[]) AND type <> ?",
        (list(artifact_ids), UNTRACKED_TYPE),
    )
    documents(
        store,
        [
            (str(row["source_id"]), REMOVED, str(row["id"]), "", str(row["sha256"] or ""))
            for row in rows
        ],
    )


def removed_by_full_sync(store: Any, source_id: str) -> None:
    rows = store.rows(
        "SELECT v.artifact_id, v.sha256 FROM document_versions v WHERE v.source_id=? "
        "AND v.staged=1 AND NOT EXISTS (SELECT 1 FROM artifacts a WHERE a.id=v.artifact_id)",
        (source_id,),
    )
    documents(
        store,
        [
            (source_id, REMOVED, str(row["artifact_id"]), "", str(row["sha256"] or ""))
            for row in rows
        ],
    )


def append_sync_event(
    store: Any,
    event_id: str,
    source_id: str | None,
    event_type: str,
    status: str,
    started_at: str | None,
    finished_at: str | None,
    details: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
) -> None:
    details = dict(details or {})
    with store.conn:
        if event_type == "sync.completed" and source_id:
            announced = store.conn.execute(
                "UPDATE change_events SET sync_event=? WHERE source_id=? AND sync_event IS NULL",
                (event_id, source_id),
            )
            if announced.rowcount:
                details["changed_documents"] = int(announced.rowcount)
        store.conn.execute(
            "INSERT INTO sync_events(id,source_id,event_type,status,started_at,finished_at,"
            "details_json,error_json) VALUES(?,?,?,?,?,?,?,?)",
            (
                event_id,
                source_id,
                event_type,
                status,
                started_at,
                finished_at,
                json.dumps(details, default=str, sort_keys=True),
                json.dumps(error, default=str, sort_keys=True) if error else None,
            ),
        )


def sync_turned(store: Any, source_id: str, failed: bool, reason: str = "") -> None:
    with store.conn:
        record(
            store,
            SYNC_FAILED if failed else SYNC_RECOVERED,
            source_id,
            payload={"source": source_id, **({"reason": reason} if reason else {})},
        )


def acknowledge(store: Any, consumer: str, event_ids: Sequence[str]) -> None:
    with store.conn:
        acknowledge_in(store, consumer, event_ids)


def acknowledge_in(store: Any, consumer: str, event_ids: Sequence[str]) -> None:
    if not event_ids:
        return
    store.conn.execute(
        "INSERT INTO change_acks(consumer, event_id, state, acked_at) "
        "SELECT ?, e, ?, ? FROM unnest(?::text[]) AS e ON CONFLICT(consumer, event_id) "
        "DO UPDATE SET state=excluded.state, next_at=NULL, acked_at=excluded.acked_at",
        (consumer, DONE, _now(), sorted(set(event_ids))),
    )


def postpone(
    store: Any,
    consumer: str,
    event_ids: Sequence[str],
    error: str,
    *,
    waits: Sequence[int] = RETRY_SECONDS,
) -> list[str]:
    now = datetime.now(UTC)
    set_aside = []
    for event_id in sorted(set(event_ids)):
        with store.conn:
            rows = store.rows(
                "SELECT attempts FROM change_acks WHERE consumer=? AND event_id=? FOR UPDATE",
                (consumer, event_id),
            )
            attempts = (int(rows[0]["attempts"]) if rows else 0) + 1
            over = attempts > len(waits)
            due = None if over else (now + timedelta(seconds=waits[attempts - 1])).isoformat()
            store.conn.execute(
                "INSERT INTO change_acks(consumer, event_id, state, attempts, next_at, error, "
                "acked_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(consumer, event_id) DO UPDATE SET "
                "state=excluded.state, attempts=excluded.attempts, next_at=excluded.next_at, "
                "error=excluded.error, acked_at=excluded.acked_at",
                (
                    consumer,
                    event_id,
                    SET_ASIDE if over else RETRY,
                    attempts,
                    due,
                    error[:500],
                    now.isoformat(),
                ),
            )
        if over:
            set_aside.append(event_id)
    return set_aside


OPEN = (
    "NOT EXISTS (SELECT 1 FROM change_acks a WHERE a.consumer=? AND a.event_id=e.id "
    "AND (a.state <> 'retry' OR a.next_at > ?))"
)


def waiting(
    store: Any,
    consumer: str,
    *,
    kinds: Sequence[str] = (),
    limit: int = 500,
    announced: bool = False,
) -> list[dict[str, Any]]:
    clause = "AND e.kind = ANY(?::text[]) " if kinds else ""
    if announced:
        clause += "AND (e.sync_event IS NOT NULL OR e.source_id IS NULL) "
    rows = store.rows(
        f"SELECT e.* FROM change_events e WHERE {OPEN} {clause}ORDER BY e.seq LIMIT ?",
        (consumer, _now(), *([list(kinds)] if kinds else []), limit),
    )
    return [decoded(row) for row in rows]


def settled(
    store: Any, after: tuple[int, int] | None, limit: int, *, kinds: Sequence[str] = ()
) -> list[dict[str, Any]]:
    txid, seq = after or (0, 0)
    clause = "AND e.kind = ANY(?::text[]) " if kinds else ""
    rows = store.rows(
        "SELECT e.* FROM change_events e WHERE (e.txid, e.seq) > (?::bigint, ?::bigint) "
        f"AND e.txid < txid_snapshot_xmin(txid_current_snapshot()) {clause}"
        "ORDER BY e.txid, e.seq LIMIT ?",
        (txid, seq, *([list(kinds)] if kinds else []), limit),
    )
    return [decoded(row) for row in rows]


def of_sync(store: Any, sync_event: str, limit: int) -> list[dict[str, Any]]:
    rows = store.rows(
        "SELECT * FROM change_events WHERE sync_event=? ORDER BY seq LIMIT ?", (sync_event, limit)
    )
    return [decoded(row) for row in rows]


def decoded(row: Any) -> dict[str, Any]:
    event = dict(row)
    event["cause"] = json.loads(event.pop("cause_json") or "{}")
    event["payload"] = json.loads(event.pop("payload_json") or "{}")
    return event
