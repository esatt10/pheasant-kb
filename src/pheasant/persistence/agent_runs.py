from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import workspace_scope
from pheasant.persistence.action_sets import SCHEMA as _SETS
from pheasant.persistence.agent_records import _dump, _home, _reach, new_id, now
from pheasant.persistence.step_lists import SCHEMA as _LISTS

_RUNS = """
-- One request to a person's agent that is followed instead of waited for.
CREATE TABLE IF NOT EXISTS agent_runs (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL DEFAULT '',
  principal TEXT NOT NULL,
  session_id TEXT NOT NULL,
  channel TEXT NOT NULL,
  ask_json TEXT NOT NULL,
  identity_json TEXT NOT NULL DEFAULT '{}',
  state TEXT NOT NULL,
  step TEXT NOT NULL DEFAULT '',
  approval_id TEXT,
  reply_json TEXT NOT NULL DEFAULT '{}',
  error TEXT,
  claim TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_runs_person ON agent_runs(workspace_id, principal, created_at);
-- The private address of one person's agent.
CREATE TABLE IF NOT EXISTS agent_addresses (
  address TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL DEFAULT '',
  principal TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL,
  UNIQUE (workspace_id, principal)
);
"""
SCHEMA = _RUNS + _LISTS + _SETS

REQUIRED_COLUMNS = {"agent_runs": "claim", "agent_addresses": "enabled"}
QUEUED, WORKING, WAITING = "queued", "working", "waiting"
DONE, FAILED, STOPPED, BROKEN = "done", "failed", "stopped", "interrupted"
OPEN = (QUEUED, WORKING)
STALE_SECONDS = 60.0
_JSON = ("ask", "identity", "reply")


def _decode(row: Any) -> dict[str, Any]:
    held = dict(row)
    for name in _JSON:
        held[name] = json.loads(held.pop(f"{name}_json") or "{}")
    return held


def _stale() -> str:
    return (datetime.now(UTC) - timedelta(seconds=STALE_SECONDS)).isoformat()


def add(state: Any, principal: str, session: str, channel: str, ask: Any, identity: Any) -> str:
    run, moment = new_id("run"), now()
    with workspace_scope.pool():
        state.execute(
            "INSERT INTO agent_runs(id, workspace_id, principal, session_id, channel, ask_json, "
            "identity_json, state, created_at, updated_at) VALUES(?,?,?,?,?,?,?,'queued',?,?)",
            (
                *(run, _home(), principal, session, channel),
                *(json.dumps(ask, default=str), _dump(identity), moment, moment),
            ),
        )
    return run


def get(state: Any, run: str, principal: str) -> dict[str, Any] | None:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM agent_runs WHERE id=? AND principal=? AND (workspace_id=? OR ?)",
            (run, principal, *_reach()),
        )
    if not rows:
        return None
    held = _decode(rows[0])
    if held["state"] in OPEN and held["updated_at"] < _stale():
        held["state"] = BROKEN
    return held


def of_approval(state: Any, approval: str) -> str | None:
    with workspace_scope.pool():
        rows = state.rows("SELECT id FROM agent_runs WHERE approval_id=? LIMIT 1", (approval,))
    return str(rows[0]["id"]) if rows else None


def moved(state: Any, approval: str, to: str) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_runs SET approval_id=?, updated_at=? "
            "WHERE approval_id=? AND state='waiting'",
            (to, now(), approval),
        )


def listed(state: Any, principal: str, limit: int) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM agent_runs WHERE (workspace_id=? OR ?) AND principal=? "
            "ORDER BY created_at DESC, id LIMIT ?",
            (*_reach(), principal, limit),
        )
    return [_decode(row) for row in rows]


def open_count(state: Any, principal: str) -> int:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT COUNT(*) AS n FROM agent_runs WHERE principal=? AND (workspace_id=? OR ?) "
            "AND state IN ('queued','working') AND updated_at>?",
            (principal, *_reach(), _stale()),
        )
    return int(rows[0]["n"])


def claim(state: Any, run: str, claim_id: str) -> bool:
    with workspace_scope.pool():
        return bool(
            state.execute_returning(
                "UPDATE agent_runs SET state='working', claim=?, updated_at=? "
                "WHERE id=? AND state='queued' RETURNING id",
                (claim_id, now(), run),
            )
        )


def beat(state: Any, run: str, claim_id: str) -> bool:
    with workspace_scope.pool():
        return bool(
            state.execute_returning(
                "UPDATE agent_runs SET updated_at=? WHERE id=? AND claim=? AND state='working' "
                "RETURNING id",
                (now(), run, claim_id),
            )
        )


def end(state: Any, run: str, claim_id: str, to: str, **values: Any) -> bool:
    moment = now()
    with workspace_scope.pool():
        return bool(
            state.execute_returning(
                "UPDATE agent_runs SET state=?, reply_json=?, error=?, approval_id=?, "
                "updated_at=?, finished_at=? WHERE id=? AND claim=? AND state='working' "
                "RETURNING id",
                (
                    *(to, _dump(values.get("reply")), values.get("error")),
                    *(values.get("approval"), moment, moment, run, claim_id),
                ),
            )
        )


def stop(state: Any, run: str) -> bool:
    with workspace_scope.pool():
        return bool(
            state.execute_returning(
                "UPDATE agent_runs SET state='stopped', updated_at=?, finished_at=? "
                "WHERE id=? AND state IN ('queued','working','waiting') RETURNING id",
                (now(), now(), run),
            )
        )


def again(state: Any, run: str, identity: Any) -> bool:
    with workspace_scope.pool():
        return bool(
            state.execute_returning(
                "UPDATE agent_runs SET state='queued', claim=NULL, error=NULL, identity_json=?, "
                "updated_at=?, finished_at=NULL WHERE id=? AND (state IN ('stopped','failed') "
                "OR (state IN ('queued','working') AND updated_at<?)) RETURNING id",
                (_dump(identity), now(), run, _stale()),
            )
        )


def settled(state: Any, run: str, reply: dict[str, Any]) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_runs SET state='done', reply_json=?, updated_at=? "
            "WHERE id=? AND state='waiting'",
            (_dump(reply), now(), run),
        )


def address_of(state: Any, principal: str) -> dict[str, Any] | None:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM agent_addresses WHERE principal=? AND workspace_id=?",
            (principal, _home()),
        )
    return dict(rows[0]) if rows else None


def set_address(state: Any, principal: str, address: str, enabled: bool) -> None:
    with workspace_scope.pool():
        state.execute(
            "INSERT INTO agent_addresses(address, workspace_id, principal, enabled, updated_at) "
            "VALUES(?,?,?,?,?) ON CONFLICT(workspace_id, principal) DO UPDATE SET "
            "address=excluded.address, enabled=excluded.enabled, updated_at=excluded.updated_at",
            (address, _home(), principal, int(enabled), now()),
        )
