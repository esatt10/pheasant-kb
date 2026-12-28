from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import workspace_scope
from pheasant.schedule_rule import from_dict, latest_due, next_after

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
CREATE INDEX IF NOT EXISTS idx_schedule_runs_open ON schedule_runs(state, due_at);
CREATE INDEX IF NOT EXISTS idx_schedule_runs_task ON schedule_runs(schedule_id, due_at);
"""

REQUIRED_COLUMNS = {"schedules": "identity_json", "schedule_runs": "by_hand"}
ACTIVE, PAUSED, PROPOSED, FINISHED = "active", "paused", "proposed", "finished"
WAITING, RUNNING, DONE, NOTHING_NEW = "waiting", "running", "done", "nothing_new"
FAILED, SKIPPED, COUNTED = "failed", "skipped", "counted"
GOING = (WAITING, RUNNING)
LATE_AFTER = timedelta(minutes=10)
COUNTED_STATES = (ACTIVE, PAUSED)
ENCODED = ("rule", "sources", "place", "evidence", "identity")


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
        "made_by, next_at, identity_json, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
        "INSERT INTO schedule_runs(id, schedule_id, kb_id, owner, due_at, late, by_hand) "
        "SELECT ?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM schedule_runs "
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
            held["id"],
        ),
    )
    return str(rows[0]["id"]) if rows else None


def take_due(state: Any, now: datetime | None = None, limit: int = 500) -> int:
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
            late = bool(missed) or moment - due > LATE_AFTER
            started += start_run(state, held, due, late=late) is not None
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


def unoffered(state: Any, limit: int = 2_000) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        return [
            decoded(row)
            for row in state.rows(
                "SELECT r.*, s.task FROM schedule_runs r JOIN schedules s ON s.id=r.schedule_id "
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
