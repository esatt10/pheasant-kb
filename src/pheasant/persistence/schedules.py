from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant import schedule_events
from pheasant.persistence import workspace_scope
from pheasant.persistence.change_events import Cause, carried
from pheasant.schedule_rule import EVENT, Rule, from_dict, latest_due, next_after

SCHEMA = """
-- A task one person asked to have done later, with the exact words they approved.
CREATE TABLE IF NOT EXISTS schedules (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  owner TEXT NOT NULL,
  task TEXT NOT NULL,
  rule_json TEXT NOT NULL,
  sources_json TEXT NOT NULL DEFAULT '[]',
  place_json TEXT NOT NULL DEFAULT '{}',
  state TEXT NOT NULL,
  pause_reason TEXT,
  made_by TEXT NOT NULL DEFAULT 'person',
  version INTEGER NOT NULL DEFAULT 1,
  next_at TEXT,
  unopened INTEGER NOT NULL DEFAULT 0,
  asked_at TEXT,
  fingerprint TEXT NOT NULL DEFAULT '',
  evidence_json TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
ALTER TABLE schedules ADD COLUMN IF NOT EXISTS identity_json TEXT NOT NULL DEFAULT '{}';
-- The steps a person approved, replayed as saved, and what last woke the task.
ALTER TABLE schedules ADD COLUMN IF NOT EXISTS steps_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE schedules ADD COLUMN IF NOT EXISTS woken_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE schedules ADD COLUMN IF NOT EXISTS seen_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE schedules ADD COLUMN IF NOT EXISTS ends_at TEXT;
CREATE INDEX IF NOT EXISTS idx_schedules_due ON schedules(next_at) WHERE state = 'active';
CREATE INDEX IF NOT EXISTS idx_schedules_owner ON schedules(kb_id, owner, state);
-- One run per task and due time.
CREATE TABLE IF NOT EXISTS schedule_runs (
  id TEXT PRIMARY KEY,
  schedule_id TEXT NOT NULL,
  kb_id TEXT NOT NULL,
  owner TEXT NOT NULL,
  due_at TEXT NOT NULL,
  late INTEGER NOT NULL DEFAULT 0,
  by_hand INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT 'waiting',
  job_key TEXT,
  started_at TEXT,
  finished_at TEXT,
  opened_at TEXT,
  result_json TEXT NOT NULL DEFAULT '{}',
  error TEXT,
  UNIQUE (schedule_id, due_at)
);
ALTER TABLE schedule_runs ADD COLUMN IF NOT EXISTS progress_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE schedule_runs ADD COLUMN IF NOT EXISTS woken_json TEXT NOT NULL DEFAULT '{}';
-- How far tasks that wait for an event have read the change feed.
CREATE TABLE IF NOT EXISTS schedule_cursor (
  id TEXT PRIMARY KEY,
  txid BIGINT NOT NULL,
  seq BIGINT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_schedule_runs_open ON schedule_runs(state, due_at);
CREATE INDEX IF NOT EXISTS idx_schedule_runs_task ON schedule_runs(schedule_id, due_at);
"""

REQUIRED_COLUMNS = {
    "schedules": "ends_at",
    "schedule_runs": "progress_json",
    "schedule_cursor": "seq",
}
ACTIVE, PAUSED, PROPOSED, FINISHED = "active", "paused", "proposed", "finished"
WAITING, RUNNING, DONE, NOTHING_NEW = "waiting", "running", "done", "nothing_new"
FAILED, SKIPPED, COUNTED = "failed", "skipped", "counted"
GOING = (WAITING, RUNNING)
LATE_AFTER = timedelta(minutes=10)
COUNTED_STATES = (ACTIVE, PAUSED)
ENCODED = ("rule", "sources", "place", "evidence", "identity", "steps", "woken")
ENDED = "ended"
BLOCKED_RETRY = timedelta(seconds=60)


class TooMany(RuntimeError):
    def __init__(self, held: int, most: int) -> None:
        self.held, self.most = held, most
        super().__init__(f"{held} of {most} schedules are used")


def stamp(moment: datetime | None = None) -> str:
    return (moment or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")


def decoded(row: Any) -> dict[str, Any]:
    found = dict(row)
    for name, empty in (
        ("rule", "{}"),
        ("sources", "[]"),
        ("place", "{}"),
        ("evidence", "[]"),
        ("result", "{}"),
        ("identity", "{}"),
        ("steps", "[]"),
        ("woken", "{}"),
        ("progress", "{}"),
    ):
        if f"{name}_json" in found:
            found[name] = json.loads(found.pop(f"{name}_json") or empty)
    return found


def _room(state: Any, owner: str, most: int, leaving_out: str = "") -> None:
    digest = hashlib.sha256(f"schedules|{owner}".encode()).digest()[:8]
    state.conn.execute(
        "SELECT pg_advisory_xact_lock(?)", (int.from_bytes(digest, "big", signed=True),)
    )
    held = counted(state, owner, leaving_out)
    if held >= most:
        raise TooMany(held, most)


def counted(state: Any, owner: str, leaving_out: str = "") -> int:
    with workspace_scope.pool(), workspace_scope.system():
        rows = state.rows(
            "SELECT COUNT(*) AS n FROM schedules WHERE owner=? AND id<>? "
            "AND state = ANY(?::text[])",
            (owner, leaving_out, list(COUNTED_STATES)),
        )
    return int(rows[0]["n"])


def add(state: Any, values: dict[str, Any], most: int | None = None) -> str:
    with state.backend.atomic():
        if most is not None:
            _room(state, values["owner"], most)
        return _insert(state, values)


def _insert(state: Any, values: dict[str, Any]) -> str:
    schedule_id, now = f"sch-{uuid.uuid4().hex[:20]}", stamp()
    state.conn.execute(
        "INSERT INTO schedules(id, kb_id, owner, task, rule_json, sources_json, place_json, state, "
        "made_by, next_at, identity_json, steps_json, ends_at, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            schedule_id,
            values["kb_id"],
            values["owner"],
            values["task"],
            json.dumps(values["rule"], sort_keys=True),
            json.dumps(values["sources"]),
            json.dumps(values["place"], sort_keys=True),
            values["state"],
            values["made_by"],
            values["next_at"],
            json.dumps(values.get("identity") or {}, sort_keys=True),
            json.dumps(values.get("steps") or [], sort_keys=True),
            values.get("ends_at"),
            now,
            now,
        ),
    )
    return schedule_id


def one(state: Any, schedule_id: str, owner: str, kb_id: str) -> dict[str, Any] | None:
    rows = state.rows(
        "SELECT * FROM schedules WHERE id=? AND owner=? AND kb_id=?", (schedule_id, owner, kb_id)
    )
    return decoded(rows[0]) if rows else None


def saved_identity(state: Any, schedule_id: str, owner: str) -> dict[str, Any]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT identity_json FROM schedules WHERE id=? AND owner=?", (schedule_id, owner)
        )
    return json.loads(rows[0]["identity_json"] or "{}") if rows else {}


def of_agents(state: Any, prefix: str) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM schedules WHERE starts_with(owner, ?) AND state='active'", (prefix,)
        )
    return [decoded(row) for row in rows]


def note_identity(state: Any, schedule_id: str, identity: dict[str, Any]) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE schedules SET identity_json=? WHERE id=?",
            (json.dumps(identity, sort_keys=True), schedule_id),
        )


def pause(state: Any, schedule_id: str, reason: str) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE schedules SET state='paused', pause_reason=?, version=version+1, updated_at=? "
            "WHERE id=? AND state='active'",
            (reason, stamp(), schedule_id),
        )


def of_owner(state: Any, owner: str, kb_id: str) -> list[dict[str, Any]]:
    return [
        decoded(row)
        for row in state.rows(
            "SELECT * FROM schedules WHERE owner=? AND kb_id=? ORDER BY created_at DESC, id",
            (owner, kb_id),
        )
    ]


def change(
    state: Any,
    schedule_id: str,
    version: int,
    values: dict[str, Any],
    *,
    owner: str = "",
    most: int | None = None,
) -> bool:
    if most is None or values.get("state") not in COUNTED_STATES:
        return _update(state, schedule_id, version, values)
    with state.backend.atomic():
        _room(state, owner, most, schedule_id)
        return _update(state, schedule_id, version, values)


def _update(state: Any, schedule_id: str, version: int, values: dict[str, Any]) -> bool:
    named = {
        f"{name}_json" if name in ENCODED else name: (
            json.dumps(value, sort_keys=True) if name in ENCODED else value
        )
        for name, value in values.items()
    }
    sets = ", ".join(f"{name}=?" for name in named)
    return bool(
        state.execute_returning(
            f"UPDATE schedules SET {sets}, version=version+1, updated_at=? "
            "WHERE id=? AND version=? RETURNING id",
            (*named.values(), stamp(), schedule_id, version),
        )
    )


def remove(state: Any, schedule_id: str) -> None:
    with state.conn:
        state.conn.execute("DELETE FROM schedule_runs WHERE schedule_id=?", (schedule_id,))
        state.conn.execute("DELETE FROM schedules WHERE id=?", (schedule_id,))


def runs(state: Any, schedule_id: str, limit: int = 20) -> list[dict[str, Any]]:
    return [
        decoded(row)
        for row in state.rows(
            "SELECT * FROM schedule_runs WHERE schedule_id=? ORDER BY due_at DESC LIMIT ?",
            (schedule_id, limit),
        )
    ]


def last_runs(state: Any, schedule_ids: list[str]) -> dict[str, dict[str, Any]]:
    return {
        str(row["schedule_id"]): decoded(row)
        for row in state.rows(
            "SELECT DISTINCT ON (schedule_id) * FROM schedule_runs "
            "WHERE schedule_id = ANY(?::text[]) ORDER BY schedule_id, due_at DESC",
            (schedule_ids,),
        )
    }


def last_answer(state: Any, schedule_id: str) -> dict[str, Any]:
    rows = state.rows(
        "SELECT result_json FROM schedule_runs WHERE schedule_id=? AND state='done' "
        "ORDER BY due_at DESC LIMIT 1",
        (schedule_id,),
    )
    return json.loads(rows[0]["result_json"] or "{}") if rows else {}


def going(state: Any, schedule_id: str) -> bool:
    return bool(
        state.rows(
            "SELECT 1 AS one FROM schedule_runs WHERE schedule_id=? "
            "AND state IN ('waiting','running') LIMIT 1",
            (schedule_id,),
        )
    )


def start_run(
    state: Any, held: dict[str, Any], due: datetime, *, late: bool = False, by_hand: bool = False
) -> str | None:
    rows = state.rows(
        "INSERT INTO schedule_runs(id, schedule_id, kb_id, owner, due_at, late, by_hand, "
        "woken_json) SELECT ?,?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM schedule_runs "
        "WHERE schedule_id=? AND state IN ('waiting','running')) "
        "ON CONFLICT(schedule_id, due_at) DO NOTHING RETURNING id",
        (
            f"run-{uuid.uuid4().hex[:20]}",
            held["id"],
            held["kb_id"],
            held["owner"],
            stamp(due),
            int(late),
            int(by_hand),
            json.dumps({} if by_hand else held.get("woken") or {}),
            held["id"],
        ),
    )
    return str(rows[0]["id"]) if rows else None


def take_due(
    state: Any, now: datetime | None = None, limit: int = 500, configured: str = ""
) -> int:
    moment, started = now or datetime.now(UTC), 0
    with workspace_scope.pool(), state.conn:
        for row in state.rows(
            "SELECT * FROM schedules WHERE state='active' AND next_at<=? "
            "ORDER BY next_at LIMIT ? FOR UPDATE SKIP LOCKED",
            (stamp(moment), limit),
        ):
            held = decoded(row)
            rule = from_dict(held["rule"])
            due, missed = latest_due(rule, datetime.fromisoformat(held["next_at"]), moment)
            late = rule.every != EVENT and (bool(missed) or moment - due > LATE_AFTER)
            made = (
                None
                if _happened(state, held, rule, configured)
                else start_run(state, held, due, late=late)
            )
            started += made is not None
            if rule.every == EVENT:
                state.conn.execute(
                    "UPDATE schedules SET next_at=?, woken_json=? WHERE id=?",
                    (None, "{}", held["id"])
                    if made
                    else (stamp(moment + BLOCKED_RETRY), json.dumps(held["woken"]), held["id"]),
                )
                continue
            after = next_after(rule, max(due, moment))
            state.conn.execute(
                "UPDATE schedules SET next_at=?, state=?, updated_at=? WHERE id=?",
                (
                    stamp(after) if after else None,
                    ACTIVE if after else FINISHED,
                    stamp(moment),
                    held["id"],
                ),
            )
    return started


def _happened(state: Any, held: dict[str, Any], rule: Rule, configured: str) -> bool:
    if not rule.unless:
        return False
    before = state.rows(
        "SELECT MAX(due_at) AS at FROM schedule_runs WHERE schedule_id=? AND by_hand=0",
        (held["id"],),
    )
    since = str(before[0]["at"] or held["created_at"])
    where = "source_id=?" if rule.about else "source_id LIKE ? AND source_id NOT LIKE '%artifact%'"
    named = rule.about or f"{held['kb_id']}~%"
    if not rule.about and held["kb_id"] == configured:
        where, named = "source_id NOT LIKE ? AND source_id NOT LIKE '%artifact%'", "%~%"
    return bool(
        state.rows(
            "SELECT 1 AS one FROM change_events WHERE kind = ANY(?::text[]) AND recorded_at>? "
            f"AND {where} LIMIT 1",
            (list(schedule_events.EVENTS[rule.unless].kinds), since, named),
        )
    )


def end_old(state: Any, days: float, now: datetime | None = None) -> int:
    moment = now or datetime.now(UTC)
    with workspace_scope.pool(), state.conn:
        state.conn.execute(
            "UPDATE schedules SET ends_at=? WHERE ends_at IS NULL AND state = ANY(?::text[])",
            (stamp(moment + timedelta(days=days)), list(COUNTED_STATES)),
        )
        return int(
            state.conn.execute(
                "UPDATE schedules SET state=?, pause_reason=?, next_at=NULL, version=version+1, "
                "updated_at=? WHERE ends_at<=? AND state = ANY(?::text[])",
                (FINISHED, ENDED, stamp(moment), stamp(moment), list(COUNTED_STATES)),
            ).rowcount
            or 0
        )


def waiting_for_events(state: Any) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        return [
            decoded(row)
            for row in state.rows(
                "SELECT * FROM schedules WHERE state='active' AND rule_json::jsonb->>'every'=? "
                "ORDER BY id",
                (EVENT,),
            )
        ]


_HEAD = "SELECT 'events', txid_snapshot_xmin(txid_current_snapshot()) - 1, 9223372036854775807"


def position(state: Any) -> tuple[int, int]:
    with workspace_scope.pool():
        state.execute(
            f"INSERT INTO schedule_cursor(id, txid, seq, updated_at) {_HEAD}, ? "
            "ON CONFLICT(id) DO NOTHING",
            (stamp(),),
        )
        row = state.rows("SELECT txid, seq FROM schedule_cursor WHERE id='events'")[0]
    return int(row["txid"]), int(row["seq"])


def forget_position(state: Any) -> None:
    with workspace_scope.pool():
        state.execute("DELETE FROM schedule_cursor WHERE id='events'")


def wake(
    state: Any,
    due: datetime,
    woken: dict[str, dict[str, Any]],
    moved: tuple[tuple[int, int], tuple[int, int]] | None = None,
) -> int:
    count = 0
    with workspace_scope.pool(), state.conn:
        if moved is not None:
            before, after = moved
            step = state.conn.execute(
                "UPDATE schedule_cursor SET txid=?, seq=?, updated_at=? "
                "WHERE id='events' AND txid=? AND seq=?",
                (*after, stamp(), *before),
            )
            if not step.rowcount:
                return 0
        for schedule_id, why in woken.items():
            rows = state.rows(
                "SELECT woken_json FROM schedules WHERE id=? AND state='active' FOR UPDATE",
                (schedule_id,),
            )
            if not rows:
                continue
            held = json.loads(rows[0]["woken_json"] or "{}")
            state.conn.execute(
                "UPDATE schedules SET next_at=COALESCE(next_at, ?), woken_json=? WHERE id=?",
                (stamp(due), json.dumps(joined(held, why)), schedule_id),
            )
            count += 1
    return count


def joined(held: dict[str, Any], more: dict[str, Any]) -> dict[str, Any]:
    if not held:
        return more
    first, second = carried(held.get("cause")), carried(more.get("cause"))
    if first is not None and second is not None:
        chain = " ".join(dict.fromkeys([*first.chain.split(), *second.chain.split()]))
        cause: Cause | None = Cause(first.root, max(first.depth, second.depth), chain=chain)
    else:
        cause = first or second
    return {
        **held,
        "count": int(held.get("count") or 0) + int(more.get("count") or 0),
        "items": [*held.get("items", []), *more.get("items", [])][:10],
        "cause": vars(cause) if cause is not None else None,
    }


def not_seen(state: Any, schedule_id: str, keys: list[str]) -> list[str]:
    if not keys:
        return []
    with workspace_scope.pool(), state.conn:
        rows = state.rows("SELECT seen_json FROM schedules WHERE id=? FOR UPDATE", (schedule_id,))
        seen = json.loads(rows[0]["seen_json"] or "[]") if rows else keys
        fresh = [key for key in keys if key not in seen]
        if fresh:
            state.conn.execute(
                "UPDATE schedules SET seen_json=? WHERE id=?",
                (json.dumps([*seen, *fresh][-20:]), schedule_id),
            )
    return fresh


def begin_step(state: Any, run_id: str, number: int) -> dict[str, Any] | None:
    with workspace_scope.pool():
        taken = state.execute_returning(
            "UPDATE schedule_runs SET progress_json=(progress_json::jsonb || ?::jsonb)::text "
            "WHERE id=? AND (progress_json::jsonb -> ?::text) IS NULL RETURNING id",
            (json.dumps({str(number): {"state": "started"}}), run_id, str(number)),
        )
        if taken:
            return None
        rows = state.rows("SELECT progress_json FROM schedule_runs WHERE id=?", (run_id,))
    return dict(json.loads(rows[0]["progress_json"]).get(str(number)) or {}) if rows else {}


def end_step(state: Any, run_id: str, number: int, told: dict[str, Any]) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE schedule_runs SET progress_json=(progress_json::jsonb || ?::jsonb)::text "
            "WHERE id=?",
            (json.dumps({str(number): told}, default=str), run_id),
        )


def asked_since(state: Any, schedule_id: str, since: datetime) -> bool:
    with workspace_scope.pool():
        return bool(
            state.rows(
                "SELECT 1 AS one FROM agent_approvals WHERE session_id=? AND level=5 "
                "AND created_at>? LIMIT 1",
                (schedule_id, stamp(since)),
            )
        )


def unoffered(state: Any, limit: int = 2_000) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        return [
            decoded(row)
            for row in state.rows(
                "SELECT r.*, s.task, s.steps_json FROM schedule_runs r "
                "JOIN schedules s ON s.id=r.schedule_id "
                "WHERE r.state='waiting' AND r.job_key IS NULL ORDER BY r.due_at, r.id LIMIT ?",
                (limit,),
            )
        ]


def mark_offered(state: Any, keys: dict[str, str]) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE schedule_runs AS r SET job_key=k.job_key "
            "FROM (SELECT unnest(?::text[]) AS id, unnest(?::text[]) AS job_key) AS k "
            "WHERE r.id=k.id",
            (list(keys), list(keys.values())),
        )


def set_run(held: Any, run_id: str, /, **values: Any) -> bool:
    if "result" in values:
        values["result_json"] = json.dumps(values.pop("result"), default=str)
    sets = ", ".join(f"{name}=?" for name in values)
    with workspace_scope.pool():
        return bool(
            held.execute_returning(
                f"UPDATE schedule_runs SET {sets} WHERE id=? AND state IN ('waiting','running') "
                "RETURNING id",
                (*values.values(), run_id),
            )
        )


def ended_elsewhere(state: Any) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        return [
            dict(row)
            for row in state.rows(
                "SELECT r.id, r.schedule_id, j.state AS job, j.error, t.state AS trigger "
                "FROM schedule_runs r JOIN run_jobs j ON j.trigger_id='schedule:'||r.schedule_id "
                "AND j.item_version=r.due_at LEFT JOIN run_triggers t ON t.id=j.trigger_id "
                "WHERE r.state IN ('waiting','running') "
                "AND j.state IN ('set_aside','stopped','counted')"
            )
        ]


def waiting_posts(state: Any, owner: str, kb_id: str) -> dict[str, str]:
    return {
        str(row["subject"]): str(row["id"])
        for row in state.rows(
            "SELECT id, subject FROM prepared_items WHERE person=? AND kb_id=? "
            "AND kind='schedule_post' AND state='open'",
            (owner, kb_id),
        )
    }
