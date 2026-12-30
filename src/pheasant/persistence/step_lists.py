from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import workspace_scope
from pheasant.persistence.agent_records import _dump, _home, _reach, now

SCHEMA = """
-- Several steps of the agent that one card shows and one runner carries out.
CREATE TABLE IF NOT EXISTS agent_lists (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL DEFAULT '',
  principal TEXT NOT NULL,
  session_id TEXT NOT NULL,
  approval_id TEXT,
  scope TEXT NOT NULL DEFAULT 'workspace',
  kb_id TEXT,
  title TEXT NOT NULL DEFAULT '',
  trigger TEXT NOT NULL DEFAULT 'asked',
  set_id TEXT,
  set_version INTEGER,
  state TEXT NOT NULL,
  stopping INTEGER NOT NULL DEFAULT 0,
  press_json TEXT NOT NULL DEFAULT '{}',
  identity_json TEXT NOT NULL DEFAULT '{}',
  page_json TEXT NOT NULL DEFAULT '{}',
  claim TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  pressed_at TEXT,
  first_done_at TEXT,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_lists_person
  ON agent_lists(workspace_id, principal, created_at);
CREATE INDEX IF NOT EXISTS idx_agent_lists_working ON agent_lists(updated_at)
  WHERE state = 'working';
CREATE INDEX IF NOT EXISTS idx_agent_lists_session ON agent_lists(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_agent_lists_set ON agent_lists(set_id, created_at);
-- One step of a list, with exactly what the card showed for it.
CREATE TABLE IF NOT EXISTS agent_list_steps (
  list_id TEXT NOT NULL,
  n INTEGER NOT NULL,
  said_json TEXT NOT NULL DEFAULT '{}',
  action_json TEXT NOT NULL DEFAULT '{}',
  shown_json TEXT NOT NULL DEFAULT '{}',
  seen TEXT NOT NULL DEFAULT '',
  after_json TEXT NOT NULL DEFAULT '[]',
  goes_on INTEGER NOT NULL DEFAULT 0,
  approval_id TEXT,
  state TEXT NOT NULL,
  pressed INTEGER NOT NULL DEFAULT 0,
  step_id TEXT,
  result_json TEXT NOT NULL DEFAULT '{}',
  started_at TEXT,
  finished_at TEXT,
  PRIMARY KEY (list_id, n)
);
"""

REQUIRED_COLUMNS = {"agent_lists": "first_done_at", "agent_list_steps": "goes_on"}
WAITING, WORKING, STOPPED, DONE, ENDED = "waiting", "working", "stopped", "done", "ended"
UNCLEAR, REFUSED, READY, RUNNING, FOLLOWING = (
    "unclear",
    "refused",
    "ready",
    "running",
    "following",
)
FAILED, UNSURE, SKIPPED, UNDONE = "failed", "unsure", "skipped", "undone"
OVER = (DONE, FAILED, UNSURE, SKIPPED, UNDONE, REFUSED, UNCLEAR)
STALE_SECONDS = 60.0
_LIST = ("press", "identity", "page")
_STEP = ("said", "action", "shown", "after", "result")


def _decode(row: Any, names: tuple[str, ...]) -> dict[str, Any]:
    held = dict(row)
    for name in names:
        held[name] = json.loads(held.pop(f"{name}_json") or "null")
    return held


def _stale() -> str:
    return (datetime.now(UTC) - timedelta(seconds=STALE_SECONDS)).isoformat(timespec="microseconds")


def add(state: Any, values: dict[str, Any], steps: Iterable[dict[str, Any]]) -> bool:
    moment = now()
    names = (
        *("id", "principal", "session_id", "approval_id", "scope", "kb_id", "title", "trigger"),
        *("set_id", "set_version", "state"),
    )
    with workspace_scope.pool(), state.conn:
        made = state.rows(
            f"INSERT INTO agent_lists(workspace_id, {', '.join(names)}, page_json, created_at, "
            f"updated_at) VALUES(?,{','.join('?' for _ in names)},?,?,?) "
            "ON CONFLICT(id) DO NOTHING RETURNING id",
            (
                _home(),
                *(values.get(name) for name in names),
                *(_dump(values.get("page")), moment, moment),
            ),
        )
        if not made:
            return False
        state.conn.executemany(
            "INSERT INTO agent_list_steps(list_id, n, said_json, action_json, shown_json, seen, "
            "after_json, goes_on, approval_id, state) VALUES(?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    *(values["id"], one["n"], _dump(one.get("said")), _dump(one.get("action"))),
                    *(_dump(one.get("shown")), one.get("seen") or ""),
                    *(json.dumps(list(one.get("after") or ())), int(bool(one.get("goes_on")))),
                    *(one.get("approval_id"), one["state"]),
                )
                for one in steps
            ],
        )
    return True


def get(state: Any, list_id: str, principals: Iterable[str]) -> dict[str, Any] | None:
    return _one(state, "id=?", list_id, principals)


def of_approval(state: Any, approval: str, principals: Iterable[str]) -> dict[str, Any] | None:
    return _one(state, "approval_id=?", approval, principals)


def _one(state: Any, where: str, value: str, principals: Iterable[str]) -> dict[str, Any] | None:
    with workspace_scope.pool():
        rows = state.rows(
            f"SELECT * FROM agent_lists WHERE {where} AND principal = ANY(?::text[]) "
            "AND (workspace_id=? OR ?)",
            (value, list(principals), *_reach()),
        )
    return _decode(rows[0], _LIST) if rows else None


def by_id(state: Any, list_id: str) -> dict[str, Any] | None:
    with workspace_scope.pool():
        rows = state.rows("SELECT * FROM agent_lists WHERE id=?", (list_id,))
    return _decode(rows[0], _LIST) if rows else None


def latest(state: Any, session: str, principals: Iterable[str]) -> dict[str, Any] | None:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM agent_lists WHERE session_id=? AND principal = ANY(?::text[]) "
            "AND (workspace_id=? OR ?) ORDER BY created_at DESC, id LIMIT 1",
            (session, list(principals), *_reach()),
        )
    return _decode(rows[0], _LIST) if rows else None


def steps(state: Any, list_id: str) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        rows = state.rows("SELECT * FROM agent_list_steps WHERE list_id=? ORDER BY n", (list_id,))
    return [_decode(row, _STEP) for row in rows]


def listed(state: Any, principals: Iterable[str], limit: int) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM agent_lists WHERE (workspace_id=? OR ?) "
            "AND principal = ANY(?::text[]) ORDER BY created_at DESC, id LIMIT ?",
            (*_reach(), list(principals), limit),
        )
    return [_decode(row, _LIST) for row in rows]


def working(state: Any, limit: int = 200) -> list[tuple[str, str]]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT id, workspace_id FROM agent_lists WHERE state='working' "
            "ORDER BY updated_at LIMIT ?",
            (limit,),
        )
    return [(str(row["id"]), str(row["workspace_id"] or "")) for row in rows]


def open_count(state: Any, principal: str) -> int:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT COUNT(*) AS n FROM agent_lists WHERE principal=? AND (workspace_id=? OR ?) "
            "AND state='working'",
            (principal, *_reach()),
        )
    return int(rows[0]["n"])


def _changed(state: Any, sql: str, params: tuple[Any, ...]) -> bool:
    with workspace_scope.pool():
        return bool(state.execute_returning(sql, params))


def press(
    state: Any, list_id: str, numbers: Iterable[int], by: dict[str, Any], identity: Any
) -> bool:
    moment = now()
    with workspace_scope.pool(), state.conn:
        held = state.rows(
            "UPDATE agent_lists SET state='working', stopping=0, press_json=?, identity_json=?, "
            "updated_at=?, pressed_at=COALESCE(pressed_at, ?), finished_at=NULL "
            "WHERE id=? AND state IN ('waiting','working','stopped','ended') RETURNING id",
            (_dump(by), _dump(identity), moment, moment, list_id),
        )
        if not held:
            return False
        state.conn.execute(
            "UPDATE agent_list_steps SET pressed=1 WHERE list_id=? AND n = ANY(?::int[]) "
            "AND state='ready'",
            (list_id, list(numbers)),
        )
    return True


def claim(state: Any, list_id: str, claim_id: str) -> tuple[dict[str, Any], bool] | None:
    with workspace_scope.pool(), state.conn:
        rows = state.rows(
            "SELECT claim FROM agent_lists WHERE id=? AND state='working' "
            "AND (claim IS NULL OR updated_at<?) FOR UPDATE SKIP LOCKED",
            (list_id, _stale()),
        )
        if not rows:
            return None
        cut_off = rows[0]["claim"] is not None
        state.conn.execute(
            "UPDATE agent_lists SET claim=?, updated_at=? WHERE id=?", (claim_id, now(), list_id)
        )
        if cut_off:
            state.conn.execute(
                "UPDATE agent_list_steps SET state='unsure', finished_at=? "
                "WHERE list_id=? AND state='running'",
                (now(), list_id),
            )
    held = by_id(state, list_id)
    return (held, cut_off) if held else None


def beat(state: Any, list_id: str, claim_id: str) -> dict[str, Any] | None:
    with workspace_scope.pool():
        rows = state.execute_returning(
            "UPDATE agent_lists SET updated_at=? WHERE id=? AND claim=? RETURNING stopping, state",
            (now(), list_id, claim_id),
        )
    return dict(rows[0]) if rows else None


def release(state: Any, list_id: str, claim_id: str, to: str) -> bool:
    ended = now() if to != WORKING else None
    return _changed(
        state,
        "UPDATE agent_lists SET claim=NULL, state=?, updated_at=?, finished_at=?, "
        "stopping=CASE WHEN ?='working' THEN stopping ELSE 0 END "
        "WHERE id=? AND claim=? AND state='working' RETURNING id",
        (to, now(), ended, to, list_id, claim_id),
    )


def stop(state: Any, list_id: str) -> bool:
    return _changed(
        state,
        "UPDATE agent_lists SET stopping=CASE WHEN claim IS NULL THEN 0 ELSE 1 END, "
        "state=CASE WHEN claim IS NULL THEN 'stopped' ELSE state END, "
        "finished_at=CASE WHEN claim IS NULL THEN ? ELSE finished_at END, updated_at=CASE "
        "WHEN claim IS NULL THEN ? ELSE updated_at END WHERE id=? "
        "AND state IN ('waiting','working') RETURNING id",
        (now(), now(), list_id),
    )


def begin_step(state: Any, list_id: str, claim_id: str, n: int) -> bool:
    return _changed(
        state,
        "UPDATE agent_list_steps SET state='running', started_at=? WHERE list_id=? AND n=? "
        "AND state='ready' AND pressed=1 AND EXISTS (SELECT 1 FROM agent_lists l "
        "WHERE l.id=? AND l.claim=?) RETURNING n",
        (now(), list_id, n, list_id, claim_id),
    )


def end_step(
    state: Any, list_id: str, n: int, to: str, result: dict[str, Any], step: str | None = None
) -> None:
    moment = now()
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_list_steps SET state=?, result_json=?, step_id=COALESCE(?, step_id), "
            "finished_at=? WHERE list_id=? AND n=? AND state IN ('ready','running','following')",
            (to, _dump(result), step, None if to == FOLLOWING else moment, list_id, n),
        )
        if to in (DONE, FOLLOWING):
            state.execute(
                "UPDATE agent_lists SET first_done_at=COALESCE(first_done_at, ?) WHERE id=?",
                (moment, list_id),
            )


def show_again(
    state: Any, list_id: str, n: int, action: Any, shown: Any, seen: str, pressed: bool
) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_list_steps SET action_json=?, shown_json=?, seen=?, pressed=? "
            "WHERE list_id=? AND n=? AND state='ready'",
            (_dump(action), _dump(shown), seen, int(pressed), list_id, n),
        )


def asked(state: Any, list_id: str, approval: str) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_lists SET approval_id=? WHERE id=?",
            (approval, list_id),
        )


def attach(state: Any, list_id: str, n: int, approval: str) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_list_steps SET approval_id=? WHERE list_id=? AND n=?",
            (approval, list_id, n),
        )


def reopen(state: Any, list_id: str, numbers: Iterable[int]) -> list[int]:
    with workspace_scope.pool():
        rows = state.execute_returning(
            "UPDATE agent_list_steps SET state='ready', pressed=0, result_json='{}', "
            "started_at=NULL, finished_at=NULL WHERE list_id=? AND n = ANY(?::int[]) "
            "AND state IN ('failed','unsure','skipped') RETURNING n",
            (list_id, list(numbers)),
        )
    return sorted(int(row["n"]) for row in rows)


def skip(state: Any, list_id: str, numbers: Iterable[int]) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_list_steps SET state='skipped', finished_at=? WHERE list_id=? "
            "AND n = ANY(?::int[]) AND state IN ('ready','failed','unsure')",
            (now(), list_id, list(numbers)),
        )


def unpress(state: Any, list_id: str, numbers: Iterable[int]) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_list_steps SET pressed=0 WHERE list_id=? AND n = ANY(?::int[]) "
            "AND state='ready'",
            (list_id, list(numbers)),
        )


def left_over(state: Any, list_id: str, n: int, shown: Any, result: Any) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_list_steps SET state='ready', pressed=0, shown_json=?, result_json=? "
            "WHERE list_id=? AND n=? AND state='running'",
            (_dump(shown), _dump(result), list_id, n),
        )


def undone(state: Any, list_id: str, n: int) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_list_steps SET state='undone' WHERE list_id=? AND n=?", (list_id, n)
        )


def settle(state: Any, list_id: str, to: str) -> bool:
    return _changed(
        state,
        "UPDATE agent_lists SET state=?, updated_at=?, finished_at=? "
        "WHERE id=? AND claim IS NULL AND state IN ('waiting','stopped','ended') RETURNING id",
        (to, now(), now(), list_id),
    )
