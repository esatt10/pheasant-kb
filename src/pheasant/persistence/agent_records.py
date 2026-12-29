from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import workspace_scope

SCHEMA = """
-- One conversation with the agent, and what its owner set for it.
CREATE TABLE IF NOT EXISTS agent_sessions (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL DEFAULT '',
  principal TEXT NOT NULL,
  place TEXT NOT NULL,
  channel TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  settings_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  words_deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_sessions_owner
  ON agent_sessions(workspace_id, principal, updated_at);
-- One row per thing the agent did, written before it is done.
CREATE TABLE IF NOT EXISTS agent_steps (
  seq BIGINT GENERATED ALWAYS AS IDENTITY,
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  workspace_id TEXT NOT NULL DEFAULT '',
  principal TEXT NOT NULL,
  kb_id TEXT,
  private_owner TEXT,
  kind TEXT NOT NULL,
  action TEXT NOT NULL,
  level INTEGER NOT NULL DEFAULT 1,
  needs TEXT NOT NULL DEFAULT '',
  trigger TEXT NOT NULL DEFAULT 'asked',
  inputs_json TEXT NOT NULL DEFAULT '{}',
  used_json TEXT NOT NULL DEFAULT '{}',
  approval_json TEXT NOT NULL DEFAULT '{}',
  state TEXT NOT NULL,
  result_json TEXT NOT NULL DEFAULT '{}',
  undo_json TEXT NOT NULL DEFAULT '{}',
  undone_by TEXT,
  error TEXT,
  cost_micros BIGINT NOT NULL DEFAULT 0,
  trace_id TEXT,
  span_id TEXT,
  started_at TEXT NOT NULL,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_steps_session ON agent_steps(session_id, seq);
CREATE INDEX IF NOT EXISTS idx_agent_steps_seq ON agent_steps(workspace_id, seq);
-- The words of a session, kept apart so they can go while the record stays.
CREATE TABLE IF NOT EXISTS agent_words (
  step_id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  said TEXT NOT NULL DEFAULT '',
  replied TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_words_session ON agent_words(session_id);
CREATE INDEX IF NOT EXISTS idx_agent_words_created ON agent_words(created_at);
-- Who opened another person's session, and the reason they gave.
CREATE TABLE IF NOT EXISTS agent_session_opens (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  owner TEXT NOT NULL,
  viewer TEXT NOT NULL,
  reason TEXT NOT NULL,
  opened_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_opens_owner ON agent_session_opens(owner, opened_at);
CREATE INDEX IF NOT EXISTS idx_agent_opens_session ON agent_session_opens(session_id, viewer);
"""

REQUIRED_COLUMNS = {
    "agent_sessions": "words_deleted_at",
    "agent_steps": "undone_by",
    "agent_words": "replied",
    "agent_session_opens": "reason",
}
STARTED, DONE, FAILED, REFUSED = "started", "done", "failed", "refused"
WAITING, UNDONE = "waiting", "undone"
_JSON = ("settings", "inputs", "used", "approval", "result", "undo")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def new_id(kind: str) -> str:
    return f"{kind}-{uuid.uuid4().hex}"


def _home() -> str:
    held = workspace_scope.accountable_workspace() or ""
    return workspace_scope.REGION.default_workspace if held == workspace_scope.OPERATOR else held


def _reach() -> tuple[str, bool]:
    return _home(), workspace_scope.accountable_workspace() == workspace_scope.OPERATOR


def _decode(row: Any) -> dict[str, Any]:
    held = dict(row)
    for name in _JSON:
        if f"{name}_json" in held:
            held[name] = json.loads(held.pop(f"{name}_json") or "{}")
    return held


def _dump(value: Any) -> str:
    return json.dumps(value or {}, sort_keys=True, default=str)


def session(state: Any, session_id: str) -> dict[str, Any] | None:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM agent_sessions WHERE id=? AND (workspace_id=? OR ?)",
            (session_id, *_reach()),
        )
    return _decode(rows[0]) if rows else None


def open_session(
    state: Any, session_id: str, principal: str, place: str, channel: str
) -> dict[str, Any] | None:
    at = now()
    with workspace_scope.pool(), state.backend.atomic():
        state.conn.execute(
            "INSERT INTO agent_sessions(id, workspace_id, principal, place, channel, created_at, "
            "updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET updated_at="
            "excluded.updated_at WHERE agent_sessions.principal=excluded.principal "
            "AND (agent_sessions.workspace_id=excluded.workspace_id OR ?)",
            (session_id, _home(), principal, place, channel, at, at, _reach()[1]),
        )
    held = session(state, session_id)
    return held if held is not None and held["principal"] == principal else None


def set_settings(state: Any, session_id: str, settings: dict[str, Any]) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_sessions SET settings_json=?, updated_at=? WHERE id=? "
            "AND (workspace_id=? OR ?)",
            (_dump(settings), now(), session_id, *_reach()),
        )


def name_session(state: Any, session_id: str, title: str) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_sessions SET title=? WHERE id=? AND title='' AND (workspace_id=? OR ?)",
            (title, session_id, *_reach()),
        )


def begin(state: Any, values: dict[str, Any], said: str = "") -> str:
    step_id, at = new_id("step"), now()
    with workspace_scope.pool(), state.backend.atomic():
        state.conn.execute(
            "INSERT INTO agent_steps(id, session_id, workspace_id, principal, kb_id, "
            "private_owner, kind, action, level, needs, trigger, inputs_json, used_json, "
            "approval_json, state, trace_id, span_id, started_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                step_id,
                values["session_id"],
                _home(),
                values["principal"],
                values.get("kb_id"),
                values.get("private_owner"),
                values["kind"],
                values["action"],
                int(values.get("level") or 1),
                values.get("needs") or "",
                values.get("trigger") or "asked",
                _dump(values.get("inputs")),
                _dump(values.get("used")),
                _dump(values.get("approval")),
                values.get("state") or STARTED,
                values.get("trace_id"),
                values.get("span_id"),
                at,
            ),
        )
        if said:
            state.conn.execute(
                "INSERT INTO agent_words(step_id, session_id, said, created_at) VALUES(?,?,?,?)",
                (step_id, values["session_id"], said, at),
            )
    return step_id


def finish(state: Any, step_id: str, how: str, **found: Any) -> None:
    with workspace_scope.pool(), state.backend.atomic():
        state.conn.execute(
            "UPDATE agent_steps SET state=?, result_json=?, undo_json=?, error=?, cost_micros=?, "
            "used_json=CASE WHEN ?='{}' THEN used_json ELSE ? END, finished_at=?, "
            "kb_id=COALESCE(kb_id, ?), private_owner=COALESCE(private_owner, ?) WHERE id=?",
            (
                how,
                _dump(found.get("result")),
                _dump(found.get("undo")),
                found.get("error"),
                int(found.get("cost_micros") or 0),
                _dump(found.get("used")),
                _dump(found.get("used")),
                now(),
                found.get("kb_id"),
                found.get("private_owner"),
                step_id,
            ),
        )
        if replied := str(found.get("replied") or ""):
            state.conn.execute(
                "INSERT INTO agent_words(step_id, session_id, replied, created_at) "
                "SELECT s.id, s.session_id, ?, s.started_at FROM agent_steps s "
                "JOIN agent_sessions h ON h.id=s.session_id WHERE s.id=? "
                "AND (h.words_deleted_at IS NULL OR h.words_deleted_at<s.started_at) "
                "ON CONFLICT(step_id) DO UPDATE SET replied=excluded.replied",
                (replied, step_id),
            )


def claim_undo(state: Any, step_id: str, principal: str, undo_step: str) -> bool:
    with workspace_scope.pool(), state.backend.atomic():
        done = state.conn.execute(
            "UPDATE agent_steps SET undone_by=? WHERE id=? AND principal=? AND state='done' "
            "AND undone_by IS NULL AND undo_json<>'{}' AND (workspace_id=? OR ?)",
            (undo_step, step_id, principal, *_reach()),
        )
        return done.rowcount == 1


def release_undo(state: Any, step_id: str, undo_step: str) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE agent_steps SET undone_by=NULL WHERE id=? AND undone_by=?",
            (step_id, undo_step),
        )


def step(state: Any, step_id: str) -> dict[str, Any] | None:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM agent_steps WHERE id=? AND (workspace_id=? OR ?)",
            (step_id, *_reach()),
        )
    return _decode(rows[0]) if rows else None


def steps(state: Any, session_id: str) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM agent_steps WHERE session_id=? AND (workspace_id=? OR ?) ORDER BY seq",
            (session_id, *_reach()),
        )
    return [_decode(row) for row in rows]


def words(state: Any, session_id: str) -> dict[str, dict[str, str]]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT step_id, said, replied FROM agent_words WHERE session_id=?", (session_id,)
        )
    return {str(row["step_id"]): {"said": row["said"], "replied": row["replied"]} for row in rows}


def sessions(
    state: Any,
    *,
    principal: str | None,
    viewer: str,
    before: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    clauses, params = ["(s.workspace_id=? OR ?)"], [*_reach()]
    if principal is not None:
        clauses.append("s.principal=?")
        params.append(principal)
    if before:
        clauses.append("s.updated_at<?")
        params.append(before)
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT s.*, COUNT(t.id) AS steps, "
            "COUNT(t.id) FILTER (WHERE t.kind='action') AS actions, "
            "COALESCE(SUM(t.cost_micros),0)::bigint AS cost_micros FROM agent_sessions s "
            "JOIN agent_steps t ON t.session_id=s.id AND "
            "(t.private_owner IS NULL OR t.private_owner=?) "
            f"WHERE {' AND '.join(clauses)} GROUP BY s.id ORDER BY s.updated_at DESC LIMIT ?",
            (viewer, *params, limit),
        )
    return [_decode(row) for row in rows]


def costs(
    state: Any, *, principal: str | None, viewer: str, by: str, since: str, limit: int
) -> list[dict[str, Any]]:
    clauses, params = ["(workspace_id=? OR ?)", "started_at>=?"], [*_reach(), since]
    if principal is not None:
        clauses.append("principal=?")
        params.append(principal)
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT substr(date_trunc(?, started_at::timestamptz AT TIME ZONE 'UTC')::text, 1, 10) "
            "AS starts, principal, COUNT(DISTINCT session_id) AS sessions, "
            "COUNT(*) FILTER (WHERE kind='action') AS actions, "
            "COALESCE(SUM(cost_micros),0)::bigint AS cost_micros FROM agent_steps "
            f"WHERE {' AND '.join(clauses)} AND (private_owner IS NULL OR private_owner=?) "
            "GROUP BY 1, 2 ORDER BY 1 DESC, cost_micros DESC, principal LIMIT ?",
            (by, *params, viewer, limit),
        )
    return [dict(row) for row in rows]


def spent(state: Any, session_id: str) -> int:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT COALESCE(SUM(cost_micros),0)::bigint AS n FROM agent_steps WHERE session_id=?",
            (session_id,),
        )
    return int(rows[0]["n"])


def note_open(state: Any, held: dict[str, Any], viewer: str, reason: str) -> str:
    open_id = new_id("open")
    with workspace_scope.pool():
        state.execute(
            "INSERT INTO agent_session_opens(id, session_id, owner, viewer, reason, opened_at) "
            "VALUES(?,?,?,?,?,?)",
            (open_id, held["id"], held["principal"], viewer, reason, now()),
        )
    return open_id


def opens(state: Any, session_id: str) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT viewer, reason, opened_at FROM agent_session_opens WHERE session_id=? "
            "ORDER BY opened_at",
            (session_id,),
        )
    return [dict(row) for row in rows]


def delete_words(state: Any, session_id: str) -> int:
    with workspace_scope.pool(), state.backend.atomic():
        gone = state.conn.execute("DELETE FROM agent_words WHERE session_id=?", (session_id,))
        state.conn.execute(
            "UPDATE agent_sessions SET title='', words_deleted_at=? WHERE id=?",
            (now(), session_id),
        )
        return int(gone.rowcount)


def expire_words(state: Any, days: int) -> int:
    limit = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="microseconds")
    with workspace_scope.pool(), state.backend.atomic():
        gone = state.conn.execute("DELETE FROM agent_words WHERE created_at<?", (limit,))
        state.conn.execute(
            "UPDATE agent_sessions SET title='', words_deleted_at=? WHERE title<>'' "
            "AND updated_at<?",
            (now(), limit),
        )
        return int(gone.rowcount)
