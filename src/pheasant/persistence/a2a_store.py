from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.a2a import protocol as p

LIVE_STATES = (p.SUBMITTED, p.WORKING, p.INPUT_REQUIRED, p.AUTH_REQUIRED)
MESSAGE_DAYS = 90


def iso(moment: datetime | None = None) -> str:
    return (moment or datetime.now(UTC)).isoformat(timespec="microseconds")


def published(state: Any, kb_id: str) -> dict[str, Any] | None:
    rows = state.rows("SELECT * FROM a2a_published WHERE kb_id=? AND published=1", (kb_id,))
    return _published(rows[0]) if rows else None


def publication(state: Any, kb_id: str) -> dict[str, Any] | None:
    rows = state.rows("SELECT * FROM a2a_published WHERE kb_id=?", (kb_id,))
    return _published(rows[0]) if rows else None


def all_published(state: Any) -> list[dict[str, Any]]:
    rows = state.rows("SELECT * FROM a2a_published WHERE published=1 ORDER BY kb_id")
    return [_published(row) for row in rows]


def _published(row: Any) -> dict[str, Any]:
    found = dict(row)
    found["skills"] = json.loads(found.pop("skills_json") or "[]")
    return found


def set_published(state: Any, row: dict[str, Any]) -> None:
    now = iso()
    state.execute(
        "INSERT INTO a2a_published(kb_id, workspace_id, published, name, description, "
        "skills_json, published_by, published_at, updated_at) VALUES(?,?,1,?,?,?,?,?,?) "
        "ON CONFLICT(kb_id) DO UPDATE SET workspace_id=excluded.workspace_id, published=1, "
        "name=excluded.name, description=excluded.description, "
        "skills_json=excluded.skills_json, published_by=excluded.published_by, "
        "published_at=excluded.published_at, updated_at=excluded.updated_at",
        (
            row["kb_id"],
            row["workspace_id"],
            row["name"],
            row["description"],
            json.dumps(row["skills"], ensure_ascii=False),
            row["published_by"],
            now,
            now,
        ),
    )


def withdraw(state: Any, kb_id: str) -> None:
    state.execute(
        "UPDATE a2a_published SET published=0, updated_at=? WHERE kb_id=?", (iso(), kb_id)
    )


def claim_message(state: Any, principal: str, message_id: str, task_id: str) -> str | None:
    state.execute(
        "INSERT INTO a2a_messages(principal, message_id, task_id, created_at) VALUES(?,?,?,?) "
        "ON CONFLICT(principal, message_id) DO NOTHING",
        (principal, message_id, task_id, iso()),
    )
    rows = state.rows(
        "SELECT task_id FROM a2a_messages WHERE principal=? AND message_id=?",
        (principal, message_id),
    )
    return str(rows[0]["task_id"]) if rows else None


def add_task(state: Any, row: dict[str, Any], task: dict[str, Any]) -> None:
    now = iso()
    state.execute(
        "INSERT INTO a2a_tasks(task_id, context_id, endpoint, kb_id, workspace_id, principal, "
        "client, binding, message_id, nonce, state, question, task_json, trace_id, created_at, "
        "updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            task["id"],
            task["contextId"],
            row["endpoint"],
            row["kb_id"],
            row["workspace_id"],
            row["principal"],
            row.get("client"),
            row["binding"],
            row["message_id"],
            row["nonce"],
            task["status"]["state"],
            row["question"],
            json.dumps(task, ensure_ascii=False),
            row.get("trace_id"),
            now,
            now,
        ),
    )


def save_task(
    state: Any, task: dict[str, Any], *, expected: tuple[str, ...] = LIVE_STATES, **columns: Any
) -> bool:
    now = iso()
    reached = task["status"]["state"]
    columns = {"state": reached, "task_json": json.dumps(task, ensure_ascii=False), **columns}
    columns["updated_at"] = now
    if reached in p.TERMINAL:
        columns["completed_at"] = now
    sets = ", ".join(f"{name}=?" for name in columns)
    marks = ",".join("?" for _ in expected)
    return bool(
        state.execute_returning(
            f"UPDATE a2a_tasks SET {sets} WHERE task_id=? AND state IN ({marks}) RETURNING task_id",
            (*columns.values(), task["id"], *expected),
        )
    )


def add_cost(state: Any, task_id: str, **columns: Any) -> None:
    sets = ", ".join(f"{name}=?" for name in columns)
    state.execute(f"UPDATE a2a_tasks SET {sets} WHERE task_id=?", (*columns.values(), task_id))


def request_cancel(state: Any, task_id: str) -> None:
    state.execute("UPDATE a2a_tasks SET cancel_requested=1 WHERE task_id=?", (task_id,))


def task_row(state: Any, task_id: str) -> dict[str, Any] | None:
    rows = state.rows("SELECT * FROM a2a_tasks WHERE task_id=?", (task_id,))
    if not rows:
        return None
    found = dict(rows[0])
    found["task"] = json.loads(found.pop("task_json"))
    return found


def context_rows(state: Any, principal: str, context_id: str, limit: int) -> list[dict[str, Any]]:
    rows = state.rows(
        "SELECT question, endpoint, state, task_json FROM a2a_tasks WHERE principal=? AND "
        "context_id=? AND state=? ORDER BY created_at DESC LIMIT ?",
        (principal, context_id, p.COMPLETED, limit),
    )
    return [{**dict(row), "task": json.loads(row["task_json"])} for row in reversed(rows)]


def list_tasks(
    state: Any,
    where: dict[str, Any],
    *,
    limit: int,
    after: tuple[str, str] | None = None,
    since: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    clauses = [f"{name}=?" for name in where]
    params: list[Any] = list(where.values())
    if since:
        clauses.append("updated_at >= ?")
        params.append(since)
    base = " AND ".join(clauses) or "1=1"
    total = state.rows(f"SELECT COUNT(*) AS n FROM a2a_tasks WHERE {base}", tuple(params))
    if after:
        base += " AND (updated_at < ? OR (updated_at = ? AND task_id < ?))"
        params += [after[0], after[0], after[1]]
    rows = state.rows(
        f"SELECT * FROM a2a_tasks WHERE {base} ORDER BY updated_at DESC, task_id DESC LIMIT ?",
        (*params, limit),
    )
    found = []
    for row in rows:
        item = dict(row)
        item["task"] = json.loads(item.pop("task_json"))
        found.append(item)
    return found, int(total[0]["n"])


def recent_count(state: Any, principal: str, seconds: int = 60) -> int:
    since = iso(datetime.now(UTC) - timedelta(seconds=seconds))
    rows = state.rows(
        "SELECT COUNT(*) AS n FROM a2a_messages WHERE principal=? AND created_at >= ?",
        (principal, since),
    )
    return int(rows[0]["n"])


def add_event(state: Any, task_id: str, seq: int, event: dict[str, Any]) -> None:
    state.execute(
        "INSERT INTO a2a_events(task_id, seq, event_json, created_at) VALUES(?,?,?,?) "
        "ON CONFLICT(task_id, seq) DO NOTHING",
        (task_id, seq, json.dumps(event, ensure_ascii=False), iso()),
    )


def next_seq(state: Any, task_id: str) -> int:
    rows = state.rows("SELECT MAX(seq) AS n FROM a2a_events WHERE task_id=?", (task_id,))
    return int(rows[0]["n"] if rows and rows[0]["n"] is not None else -1) + 1


def events_after(state: Any, task_id: str, seq: int) -> list[tuple[int, dict[str, Any]]]:
    rows = state.rows(
        "SELECT seq, event_json FROM a2a_events WHERE task_id=? AND seq>? ORDER BY seq",
        (task_id, seq),
    )
    return [(int(row["seq"]), json.loads(row["event_json"])) for row in rows]


def set_push(state: Any, row: dict[str, Any]) -> None:
    state.execute(
        "INSERT INTO a2a_push(task_id, config_id, principal, url, scheme, sealed, created_at) "
        "VALUES(?,?,?,?,?,?,?) ON CONFLICT(task_id, config_id) DO UPDATE SET url=excluded.url, "
        "scheme=excluded.scheme, sealed=excluded.sealed",
        (
            row["task_id"],
            row["config_id"],
            row["principal"],
            row["url"],
            row.get("scheme"),
            row.get("sealed"),
            iso(),
        ),
    )


def pushes(state: Any, task_id: str) -> list[dict[str, Any]]:
    rows = state.rows("SELECT * FROM a2a_push WHERE task_id=? ORDER BY created_at", (task_id,))
    return [dict(row) for row in rows]


def push_outcome(state: Any, task_id: str, config_id: str, seq: int, outcome: str) -> None:
    state.execute(
        "UPDATE a2a_push SET delivered_seq=?, last_outcome=? WHERE task_id=? AND config_id=?",
        (seq, outcome[:200], task_id, config_id),
    )


def drop_push(state: Any, task_id: str, config_id: str) -> None:
    state.execute("DELETE FROM a2a_push WHERE task_id=? AND config_id=?", (task_id, config_id))


def stale(state: Any, before: str) -> list[dict[str, Any]]:
    rows = state.rows(
        "SELECT task_id, task_json FROM a2a_tasks WHERE state IN (?,?) AND updated_at < ?",
        (p.SUBMITTED, p.WORKING, before),
    )
    return [{"task_id": row["task_id"], "task": json.loads(row["task_json"])} for row in rows]


def prune(state: Any, days: int) -> None:
    before = iso(datetime.now(UTC) - timedelta(days=days))
    old = "SELECT task_id FROM a2a_tasks WHERE updated_at < ?"
    for table in ("a2a_events", "a2a_push"):
        state.execute(f"DELETE FROM {table} WHERE task_id IN ({old})", (before,))
    state.execute("DELETE FROM a2a_tasks WHERE updated_at < ?", (before,))
    state.execute(
        "DELETE FROM a2a_messages WHERE created_at < ?",
        (iso(datetime.now(UTC) - timedelta(days=max(days, MESSAGE_DAYS))),),
    )


def forget_endpoint(state: Any, principal: str, endpoint: str) -> None:
    given = (endpoint, principal)
    mine = "SELECT task_id FROM a2a_tasks WHERE endpoint=? AND principal=?"
    for table in ("a2a_events", "a2a_push"):
        state.execute(f"DELETE FROM {table} WHERE task_id IN ({mine})", given)
    state.execute("DELETE FROM a2a_tasks WHERE endpoint=? AND principal=?", given)


def week(state: Any, kb_id: str) -> dict[str, Any]:
    since = iso(datetime.now(UTC) - timedelta(days=7))
    rows = state.rows(
        "SELECT COUNT(*) AS tasks, "
        "SUM(CASE WHEN state=? THEN 1 ELSE 0 END) AS refused, "
        "SUM(CASE WHEN state=? THEN 1 ELSE 0 END) AS completed, "
        "SUM(cost_micros) AS micros, "
        "percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) AS p95 "
        "FROM a2a_tasks WHERE kb_id=? AND created_at >= ?",
        (p.REJECTED, p.COMPLETED, kb_id, since),
    )
    row = dict(rows[0])
    return {
        "days": 7,
        "tasks": int(row["tasks"] or 0),
        "completed": int(row["completed"] or 0),
        "refused": int(row["refused"] or 0),
        "p95_ms": round(float(row["p95"]), 1) if row["p95"] is not None else None,
        "cost_micros": int(row["micros"]) if row["micros"] is not None else None,
    }
