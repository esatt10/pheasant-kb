from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

SCHEMA = """
-- One row per Exa call (`persistence/exa_calls.py`).
CREATE TABLE IF NOT EXISTS exa_calls (
  id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  day TEXT NOT NULL,
  workspace_id TEXT NOT NULL DEFAULT '',
  kb_id TEXT NOT NULL DEFAULT '',
  principal TEXT NOT NULL DEFAULT '',
  tenant_id TEXT NOT NULL DEFAULT '',
  caller TEXT NOT NULL DEFAULT '',
  feature TEXT NOT NULL,
  endpoint TEXT NOT NULL,
  search_type TEXT NOT NULL DEFAULT '',
  resolved_type TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL DEFAULT '',
  subject TEXT NOT NULL DEFAULT '',
  redacted BIGINT NOT NULL DEFAULT 0,
  requested INTEGER NOT NULL DEFAULT 0,
  results INTEGER NOT NULL DEFAULT 0,
  cost_micros BIGINT,
  cost_source TEXT NOT NULL DEFAULT 'none',
  latency_ms INTEGER NOT NULL DEFAULT 0,
  outcome TEXT NOT NULL,
  error TEXT NOT NULL DEFAULT '',
  request_id TEXT NOT NULL DEFAULT '',
  connection TEXT NOT NULL DEFAULT '',
  key_owner TEXT NOT NULL DEFAULT 'workspace'
);
CREATE INDEX IF NOT EXISTS idx_exa_calls_scope ON exa_calls(workspace_id, kb_id, day);
CREATE INDEX IF NOT EXISTS idx_exa_calls_time ON exa_calls(created_at, id);
"""

REQUIRED_COLUMNS = {"exa_calls": "key_owner"}

COLUMNS = (
    "id",
    "created_at",
    "day",
    "workspace_id",
    "kb_id",
    "principal",
    "tenant_id",
    "caller",
    "feature",
    "endpoint",
    "search_type",
    "resolved_type",
    "category",
    "subject",
    "redacted",
    "requested",
    "results",
    "cost_micros",
    "cost_source",
    "latency_ms",
    "outcome",
    "error",
    "request_id",
    "connection",
    "key_owner",
)

_TEXT_DEFAULTS = {
    "workspace_id": "",
    "kb_id": "",
    "principal": "",
    "tenant_id": "",
    "caller": "",
    "search_type": "",
    "resolved_type": "",
    "category": "",
    "subject": "",
    "cost_source": "none",
    "error": "",
    "request_id": "",
    "connection": "",
    "key_owner": "workspace",
}
_INT_DEFAULTS = {"redacted": 0, "requested": 0, "results": 0, "latency_ms": 0}


def record(state: Any, row: dict[str, Any]) -> str:
    now = datetime.now(UTC)
    values: dict[str, Any] = {**_TEXT_DEFAULTS, **_INT_DEFAULTS, "cost_micros": None}
    values.update({k: v for k, v in row.items() if k in COLUMNS})
    values["id"] = str(values.get("id") or uuid.uuid4().hex)
    values["created_at"] = str(
        values.get("created_at") or now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    )
    values["day"] = str(values.get("day") or values["created_at"][:10])
    for key, default in _TEXT_DEFAULTS.items():
        values[key] = str(values.get(key) if values.get(key) is not None else default)
    for key in _INT_DEFAULTS:
        values[key] = int(values.get(key) or 0)
    if values["cost_micros"] is not None:
        values["cost_micros"] = int(values["cost_micros"])
    values["error"] = values["error"][:300]
    state.conn.execute(
        f"INSERT INTO exa_calls({','.join(COLUMNS)}) VALUES({','.join('?' * len(COLUMNS))}) "
        "ON CONFLICT(id) DO NOTHING",
        tuple(values[column] for column in COLUMNS),
    )
    state.conn.commit()
    return values["id"]


def spent_micros(state: Any, *, workspace: str, kb_id: str | None, since_day: str) -> int:
    sql = (
        "SELECT COALESCE(SUM(cost_micros), 0) AS spent FROM exa_calls "
        "WHERE workspace_id=? AND day>=? AND outcome='ok'"
    )
    params: list[Any] = [workspace, since_day]
    if kb_id is not None:
        sql += " AND kb_id=?"
        params.append(kb_id)
    rows = state.rows(sql, tuple(params))
    return int(rows[0]["spent"] or 0) if rows else 0


def page(
    state: Any,
    *,
    workspace: str | None,
    kb_id: str | None,
    feature: str | None,
    since_day: str,
    limit: int,
    before: tuple[str, str] | None,
) -> list[dict[str, Any]]:
    clauses, params = ["day>=?"], [since_day]
    if workspace is not None:
        clauses.append("workspace_id=?")
        params.append(workspace)
    if kb_id is not None:
        clauses.append("kb_id=?")
        params.append(kb_id)
    if feature is not None:
        clauses.append("feature=?")
        params.append(feature)
    if before is not None:
        clauses.append("(created_at<? OR (created_at=? AND id<?))")
        params.extend([before[0], before[0], before[1]])
    rows = state.rows(
        f"SELECT {','.join(COLUMNS)} FROM exa_calls WHERE {' AND '.join(clauses)} "
        "ORDER BY created_at DESC, id DESC LIMIT ?",
        (*params, max(1, int(limit))),
    )
    return [dict(row) for row in rows]


def totals(state: Any, *, workspace: str | None, since_day: str) -> list[dict[str, Any]]:
    clauses, params = ["day>=?"], [since_day]
    if workspace is not None:
        clauses.append("workspace_id=?")
        params.append(workspace)
    rows = state.rows(
        "SELECT workspace_id, kb_id, feature, endpoint, outcome, day, COUNT(*) AS calls, "
        "COALESCE(SUM(results), 0) AS results, "
        "COALESCE(SUM(cost_micros), 0) AS cost_micros, "
        "COALESCE(SUM(CASE WHEN cost_source='estimate' THEN cost_micros ELSE 0 END), 0) "
        "AS estimated_micros, COALESCE(SUM(latency_ms), 0) AS latency_ms "
        f"FROM exa_calls WHERE {' AND '.join(clauses)} "
        "GROUP BY workspace_id, kb_id, feature, endpoint, outcome, day "
        "ORDER BY day, workspace_id, kb_id, feature, endpoint, outcome",
        tuple(params),
    )
    return [
        {
            **dict(row),
            **{
                k: int(row[k] or 0)
                for k in ("calls", "results", "cost_micros", "estimated_micros", "latency_ms")
            },
        }
        for row in rows
    ]


def prune(state: Any, before_day: str) -> int:
    cursor = state.conn.execute("DELETE FROM exa_calls WHERE day<?", (before_day,))
    state.conn.commit()
    return int(getattr(cursor, "rowcount", 0) or 0)
