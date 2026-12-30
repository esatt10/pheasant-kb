from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import workspace_scope
from pheasant.persistence.agent_records import _dump, _home, _reach, new_id, now

SCHEMA = """
-- One card the agent showed. It works once, for its own person, until it lapses.
CREATE TABLE IF NOT EXISTS agent_approvals (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  step_id TEXT,
  workspace_id TEXT NOT NULL DEFAULT '',
  principal TEXT NOT NULL,
  kb_id TEXT,
  private_owner TEXT,
  scope TEXT NOT NULL DEFAULT 'workspace',
  level INTEGER NOT NULL DEFAULT 4,
  code TEXT NOT NULL,
  action_json TEXT NOT NULL,
  then_json TEXT NOT NULL DEFAULT '[]',
  shown_json TEXT NOT NULL DEFAULT '{}',
  state TEXT NOT NULL DEFAULT 'waiting',
  decided_by TEXT,
  decided_how TEXT,
  result_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_approvals_person
  ON agent_approvals(workspace_id, principal, state, created_at);
CREATE INDEX IF NOT EXISTS idx_agent_approvals_code ON agent_approvals(session_id, code);
-- What a delete names, fixed when the card is shown, and what became of each.
CREATE TABLE IF NOT EXISTS agent_approval_items (
  approval_id TEXT NOT NULL,
  n INTEGER NOT NULL,
  kind TEXT NOT NULL,
  target TEXT NOT NULL,
  label TEXT NOT NULL,
  version TEXT NOT NULL DEFAULT '',
  kb_id TEXT,
  state TEXT NOT NULL DEFAULT 'waiting',
  note TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL,
  PRIMARY KEY (approval_id, n)
);
-- What was deleted and is kept until a day, so it can come back.
CREATE TABLE IF NOT EXISTS held_removals (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL DEFAULT '',
  principal TEXT NOT NULL,
  kb_id TEXT,
  private_owner TEXT,
  kind TEXT NOT NULL,
  target TEXT NOT NULL,
  label TEXT NOT NULL,
  approval_id TEXT,
  file_item TEXT,
  data_json TEXT NOT NULL DEFAULT '{}',
  state TEXT NOT NULL DEFAULT 'held',
  held_at TEXT NOT NULL,
  until TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_held_removals_open
  ON held_removals(kind, target) WHERE state = 'held';
CREATE INDEX IF NOT EXISTS idx_held_removals_until ON held_removals(state, until);
"""

REQUIRED_COLUMNS = {
    "agent_approvals": "decided_how",
    "agent_approval_items": "note",
    "held_removals": "file_item",
}
WAITING, RUNNING, DONE, DECLINED, LAPSED = "waiting", "running", "done", "declined", "lapsed"
HELD, BACK, GONE = "held", "back", "gone"
LEFT_OUT = "left_out"
STALE_SECONDS = 90.0
_JSON = ("action", "then", "shown", "result", "data")


def after(**span: float) -> str:
    return (datetime.now(UTC) + timedelta(**span)).isoformat(timespec="microseconds")


def _decode(row: Any) -> dict[str, Any]:
    held = dict(row)
    for name in _JSON:
        if f"{name}_json" in held:
            held[name] = json.loads(held.pop(f"{name}_json") or "null")
    return held


def add(state: Any, values: dict[str, Any], items: Iterable[dict[str, Any]], hours: float) -> str:
    approval, moment = new_id("ap"), now()
    names = (
        *("session_id", "step_id", "principal", "kb_id", "private_owner", "scope", "level"),
        "code",
    )
    with workspace_scope.pool(), state.conn:
        state.conn.execute(
            "UPDATE agent_approvals SET state='lapsed', updated_at=? "
            "WHERE session_id=? AND code=? AND principal=? AND state='waiting'",
            (moment, values["session_id"], values["code"], values["principal"]),
        )
        state.conn.execute(
            f"INSERT INTO agent_approvals(id, workspace_id, {', '.join(names)}, action_json, "
            "then_json, shown_json, created_at, expires_at, updated_at) "
            f"VALUES(?,?,{','.join('?' for _ in names)},?,?,?,?,?,?)",
            (
                approval,
                _home(),
                *(values.get(name) for name in names),
                json.dumps(values["action"], default=str),
                json.dumps(values.get("then") or [], default=str),
                _dump(values.get("shown")),
                moment,
                after(hours=hours),
                moment,
            ),
        )
        rows = [
            (
                *(approval, n, one["kind"], one["target"], one["label"]),
                *(one.get("version") or "", one.get("kb_id"), moment),
            )
            for n, one in enumerate(items)
        ]
        for start in range(0, len(rows), 1000):
            state.conn.executemany(
                "INSERT INTO agent_approval_items(approval_id, n, kind, target, label, version, "
                "kb_id, updated_at) VALUES(?,?,?,?,?,?,?,?)",
                rows[start : start + 1000],
            )
    return approval


def get(state: Any, approval: str, principals: list[str]) -> dict[str, Any] | None:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM agent_approvals WHERE id=? AND principal = ANY(?::text[]) "
            "AND (workspace_id=? OR ?)",
            (approval, principals, *_reach()),
        )
    return _decode(rows[0]) if rows else None


def by_code(state: Any, session: str, code: str, principals: list[str]) -> dict[str, Any] | None:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM agent_approvals WHERE session_id=? AND code=? "
            "AND principal = ANY(?::text[]) ORDER BY created_at DESC LIMIT 1",
            (session, code, principals),
        )
    return _decode(rows[0]) if rows else None


def listed(
    state: Any, principals: list[str], states: tuple[str, ...], limit: int
) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM agent_approvals WHERE (workspace_id=? OR ?) "
            "AND principal = ANY(?::text[]) AND state = ANY(?::text[]) "
            "ORDER BY created_at DESC, id LIMIT ?",
            (*_reach(), principals, list(states), limit),
        )
    return [_decode(row) for row in rows]


def items(
    state: Any,
    approval: str,
    *,
    only: str | None = None,
    after: int = -1,
    limit: int = 500,
) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM agent_approval_items WHERE approval_id=? AND n>? "
            "AND (?::text IS NULL OR state=?) ORDER BY n LIMIT ?",
            (approval, after, only, only, limit),
        )
    return [dict(row) for row in rows]


def counts(state: Any, approval: str) -> dict[str, int]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT state, COUNT(*) AS n FROM agent_approval_items WHERE approval_id=? "
            "GROUP BY state",
            (approval,),
        )
    return {str(row["state"]): int(row["n"]) for row in rows}


def start(state: Any, approval: str, by: str, how: str) -> bool:
    stale = (datetime.now(UTC) - timedelta(seconds=STALE_SECONDS)).isoformat()
    with workspace_scope.pool():
        return bool(
            state.execute_returning(
                "UPDATE agent_approvals SET state='running', decided_by=?, decided_how=?, "
                "updated_at=? WHERE id=? AND ((state='waiting' AND expires_at>?) "
                "OR (state='running' AND updated_at<?)) RETURNING id",
                (by, how, now(), approval, now(), stale),
            )
        )


def beat(state: Any, approval: str) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_approvals SET updated_at=? WHERE id=? AND state='running'",
            (now(), approval),
        )


def end(state: Any, approval: str, to: str, result: dict[str, Any], by: str | None = None) -> bool:
    with workspace_scope.pool():
        return bool(
            state.execute_returning(
                "UPDATE agent_approvals SET state=?, result_json=?, "
                "decided_by=COALESCE(?, decided_by), updated_at=? "
                "WHERE id=? AND state IN ('waiting','running') RETURNING id",
                (to, _dump(result), by, now(), approval),
            )
        )


def end_running(state: Any, approval: str, result: dict[str, Any]) -> bool:
    with workspace_scope.pool():
        return bool(
            state.execute_returning(
                "UPDATE agent_approvals SET state='done', result_json=?, updated_at=? "
                "WHERE id=? AND state='running' RETURNING id",
                (_dump(result), now(), approval),
            )
        )


def settle(state: Any, approval: str, numbers: list[int], to: str, note: str = "") -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_approval_items SET state=?, note=?, updated_at=? "
            "WHERE approval_id=? AND n = ANY(?::int[])",
            (to, note, now(), approval, numbers),
        )


def hold(state: Any, values: dict[str, Any], days: float) -> str | None:
    held, moment = new_id("hd"), now()
    names = ("principal", "kb_id", "private_owner", "kind", "target", "label", "approval_id")
    with workspace_scope.pool():
        rows = state.execute_returning(
            f"INSERT INTO held_removals(id, workspace_id, {', '.join(names)}, data_json, held_at, "
            f"until, updated_at) VALUES(?,?,{','.join('?' for _ in names)},?,?,?,?) "
            "ON CONFLICT (kind, target) WHERE state='held' DO UPDATE SET "
            "approval_id=COALESCE(held_removals.approval_id, excluded.approval_id) RETURNING id",
            (
                held,
                _home(),
                *(values.get(name) for name in names),
                _dump(values.get("data")),
                moment,
                after(days=days),
                moment,
            ),
        )
    return str(rows[0]["id"]) if rows else None


def holds(
    state: Any,
    *,
    principal: str | None = None,
    approval: str | None = None,
    hold_id: str | None = None,
    kind: str | None = None,
    target: str | None = None,
    until: str | None = None,
    limit: int = 1000,
) -> list[dict[str, Any]]:
    where, params = ["state='held'"], []
    for column, value in (
        ("principal", principal),
        ("approval_id", approval),
        ("id", hold_id),
        ("kind", kind),
        ("target", target),
    ):
        if value is not None:
            where.append(f"{column}=?")
            params.append(value)
    if until is not None:
        where.append("until<=?")
        params.append(until)
    if principal is not None:
        where.append("(workspace_id=? OR ?)")
        params += _reach()
    with workspace_scope.pool():
        rows = state.rows(
            f"SELECT * FROM held_removals WHERE {' AND '.join(where)} ORDER BY until, id LIMIT ?",
            (*params, limit),
        )
    return [_decode(row) for row in rows]


def of_item(state: Any, file_item: str) -> dict[str, Any] | None:
    with workspace_scope.pool():
        rows = state.rows("SELECT * FROM held_removals WHERE file_item=?", (file_item,))
    return _decode(rows[0]) if rows else None


def with_file(state: Any, hold_id: str, file_item: str) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE held_removals SET file_item=?, updated_at=? WHERE id=?",
            (file_item, now(), hold_id),
        )


def release(state: Any, hold_id: str, to: str) -> bool:
    with workspace_scope.pool():
        return bool(
            state.execute_returning(
                "UPDATE held_removals SET state=?, updated_at=? WHERE id=? AND state='held' "
                "RETURNING id",
                (to, now(), hold_id),
            )
        )


def retake(state: Any, hold_id: str) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE held_removals SET state='held', updated_at=? WHERE id=? AND state='back'",
            (now(), hold_id),
        )


def again(state: Any, approval: str, result: dict[str, Any]) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_approvals SET state='waiting', result_json=?, updated_at=? "
            "WHERE id=? AND state='running'",
            (_dump(result), now(), approval),
        )
