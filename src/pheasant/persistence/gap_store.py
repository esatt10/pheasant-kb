"""Rows behind the knowledge gaps queue (`artifacts/gaps.py`).

Free functions over a state store, like `receipts.py`: one bounded context,
kept out of `state_store.py`, which the module ratchet wants split rather than
grown. The DDL lives here and joins ``CORE_SCHEMA`` in `schema.py`.

Four tables, each one fact:

* ``knowledge_gaps`` -- one row per question the region could not answer, its
  state, cause, owner and how it was resolved.
* ``knowledge_gap_asks`` -- one row per time somebody asked it, keyed by the
  observation that recorded the ask, so grouping the same ledger twice counts
  each ask once. Demand is counted from these, over a window, when read.
* ``knowledge_gap_events`` -- the history: every change of state, cause or
  owner, every re-ask and its outcome. Never rewritten.
* ``answer_feedback`` -- a person's "Not answered" mark on an answer.

Gaps are rows, not records. A gap written as an indexed record would be a
document the region could retrieve, and the re-ask that decides whether a gap
is closed could then find the gap itself.
"""

from __future__ import annotations

import json
from typing import Any

GAP_SCHEMA = """
-- The knowledge gaps queue (`artifacts/gaps.py`): questions the region could
-- not answer, grouped, ranked by demand and kept until evidence closes them.
CREATE TABLE IF NOT EXISTS knowledge_gaps (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  question TEXT NOT NULL,
  tokens_json TEXT NOT NULL,
  status TEXT NOT NULL,
  cause TEXT NOT NULL,
  cause_detail_json TEXT,
  owner TEXT,
  resolution_json TEXT,
  seen_paths_json TEXT,
  rejected_demand INTEGER,
  recheck_count INTEGER NOT NULL DEFAULT 0,
  last_rechecked_at TEXT,
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_knowledge_gaps_status
  ON knowledge_gaps(kb_id, status, last_seen);
CREATE TABLE IF NOT EXISTS knowledge_gap_asks (
  gap_id TEXT NOT NULL,
  ask_id TEXT NOT NULL,
  kb_id TEXT NOT NULL,
  signal TEXT NOT NULL,
  question TEXT NOT NULL,
  principal TEXT,
  session_id TEXT,
  modality TEXT,
  asked_at TEXT NOT NULL,
  PRIMARY KEY (gap_id, ask_id)
);
CREATE INDEX IF NOT EXISTS idx_knowledge_gap_asks_kb
  ON knowledge_gap_asks(kb_id, asked_at);
CREATE TABLE IF NOT EXISTS knowledge_gap_events (
  id TEXT PRIMARY KEY,
  gap_id TEXT NOT NULL,
  kb_id TEXT NOT NULL,
  at TEXT NOT NULL,
  actor TEXT,
  action TEXT NOT NULL,
  detail_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_knowledge_gap_events_gap
  ON knowledge_gap_events(gap_id, at);
CREATE TABLE IF NOT EXISTS answer_feedback (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  interaction_id TEXT,
  verdict TEXT NOT NULL,
  question TEXT NOT NULL,
  reason TEXT,
  principal TEXT,
  session_id TEXT,
  modality TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_answer_feedback_kb
  ON answer_feedback(kb_id, created_at);
"""

#: Tables -> newest column, merged into `_migrate_postgres`'s ``required`` map
#: so an upgraded region creates them (CLAUDE.md §6, the first trap).
REQUIRED_COLUMNS = {
    "knowledge_gaps": "updated_at",
    "knowledge_gap_asks": "asked_at",
    "knowledge_gap_events": "detail_json",
    "answer_feedback": "created_at",
}

_GAP_COLUMNS = (
    "id, kb_id, question, tokens_json, status, cause, cause_detail_json, owner, "
    "resolution_json, seen_paths_json, rejected_demand, recheck_count, "
    "last_rechecked_at, first_seen, last_seen, created_at, updated_at"
)


def _loads(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _gap(row: Any) -> dict[str, Any]:
    gap = dict(row)
    gap["tokens"] = _loads(gap.pop("tokens_json", None), [])
    gap["cause_detail"] = _loads(gap.pop("cause_detail_json", None), {})
    gap["resolution"] = _loads(gap.pop("resolution_json", None), None)
    gap["seen_paths"] = _loads(gap.pop("seen_paths_json", None), [])
    return gap


def get(state: Any, kb_id: str, gap_id: str) -> dict[str, Any] | None:
    rows = state.rows(
        f"SELECT {_GAP_COLUMNS} FROM knowledge_gaps WHERE kb_id=? AND id=?", (kb_id, gap_id)
    )
    return _gap(rows[0]) if rows else None


def live(state: Any, kb_id: str) -> list[dict[str, Any]]:
    """Every gap a new ask can join: all but closed ones, which a new ask reopens."""

    return [
        _gap(row)
        for row in state.rows(
            f"SELECT {_GAP_COLUMNS} FROM knowledge_gaps WHERE kb_id=? ORDER BY id", (kb_id,)
        )
    ]


def listing(state: Any, kb_id: str, statuses: tuple[str, ...] | None) -> list[dict[str, Any]]:
    sql = f"SELECT {_GAP_COLUMNS} FROM knowledge_gaps WHERE kb_id=?"
    params: list[Any] = [kb_id]
    if statuses:
        sql += f" AND status IN ({','.join('?' for _ in statuses)})"
        params.extend(statuses)
    return [_gap(row) for row in state.rows(sql + " ORDER BY last_seen DESC, id", tuple(params))]


def insert(state: Any, gap: dict[str, Any]) -> None:
    state.execute(
        f"""INSERT INTO knowledge_gaps({_GAP_COLUMNS})
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO NOTHING""",
        (
            gap["id"],
            gap["kb_id"],
            gap["question"],
            json.dumps(gap.get("tokens") or []),
            gap["status"],
            gap["cause"],
            json.dumps(gap.get("cause_detail") or {}, sort_keys=True),
            gap.get("owner"),
            json.dumps(gap["resolution"]) if gap.get("resolution") is not None else None,
            json.dumps(gap.get("seen_paths") or []),
            gap.get("rejected_demand"),
            int(gap.get("recheck_count") or 0),
            gap.get("last_rechecked_at"),
            gap["first_seen"],
            gap["last_seen"],
            gap["created_at"],
            gap["updated_at"],
        ),
    )


#: Columns `update` may set, and how each is stored.
_UPDATABLE = {
    "question": None,
    "status": None,
    "cause": None,
    "cause_detail": "cause_detail_json",
    "owner": None,
    "resolution": "resolution_json",
    "seen_paths": "seen_paths_json",
    "rejected_demand": None,
    "recheck_count": None,
    "last_rechecked_at": None,
    "first_seen": None,
    "last_seen": None,
    "updated_at": None,
}


def update(state: Any, kb_id: str, gap_id: str, **fields: Any) -> None:
    assignments: list[str] = []
    params: list[Any] = []
    for key, value in fields.items():
        if key not in _UPDATABLE:
            raise KeyError(key)
        column = _UPDATABLE[key] or key
        if _UPDATABLE[key]:
            value = None if value is None else json.dumps(value, sort_keys=True)
        assignments.append(f"{column}=?")
        params.append(value)
    if not assignments:
        return
    state.execute(
        f"UPDATE knowledge_gaps SET {', '.join(assignments)} WHERE kb_id=? AND id=?",
        (*params, kb_id, gap_id),
    )


def add_ask(state: Any, gap_id: str, ask: dict[str, Any]) -> None:
    """Record one ask. A repeat of the same observation is a no-op."""

    state.execute(
        """INSERT INTO knowledge_gap_asks(
               gap_id, ask_id, kb_id, signal, question, principal, session_id,
               modality, asked_at)
           VALUES(?,?,?,?,?,?,?,?,?)
           ON CONFLICT(gap_id, ask_id) DO NOTHING""",
        (
            gap_id,
            ask["id"],
            ask["kb_id"],
            ask["signal"],
            ask["question"],
            ask.get("principal"),
            ask.get("session_id"),
            ask.get("modality"),
            ask["asked_at"],
        ),
    )


def asked(state: Any, kb_id: str, ask_ids: list[str]) -> set[str]:
    """Which of these observations already joined a gap."""

    found: set[str] = set()
    for start in range(0, len(ask_ids), 500):
        batch = ask_ids[start : start + 500]
        rows = state.rows(
            "SELECT ask_id FROM knowledge_gap_asks WHERE kb_id=? AND ask_id IN "
            f"({','.join('?' for _ in batch)})",
            (kb_id, *batch),
        )
        found.update(str(row["ask_id"]) for row in rows)
    return found


def asks(state: Any, gap_id: str, limit: int = 200) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            """SELECT ask_id, signal, question, principal, session_id, modality, asked_at
               FROM knowledge_gap_asks WHERE gap_id=? ORDER BY asked_at DESC LIMIT ?""",
            (gap_id, int(limit)),
        )
    ]


def demand(state: Any, kb_id: str, since: str | None) -> dict[str, dict[str, Any]]:
    """Per gap: asks, distinct askers, surfaces and signals, over a window.

    One pass over the window's asks rather than a query per gap: the list is
    every gap, and the window bounds the rows.
    """

    sql = (
        "SELECT gap_id, signal, principal, session_id, modality, asked_at, ask_id "
        "FROM knowledge_gap_asks WHERE kb_id=?"
    )
    params: list[Any] = [kb_id]
    if since:
        sql += " AND asked_at >= ?"
        params.append(since)
    totals: dict[str, dict[str, Any]] = {}
    for row in state.rows(sql, tuple(params)):
        entry = totals.setdefault(
            str(row["gap_id"]),
            {"asks": 0, "askers": set(), "surfaces": {}, "signals": {}, "last": None},
        )
        entry["asks"] += 1
        entry["askers"].add(row["session_id"] or row["principal"] or row["ask_id"])
        surface = str(row["modality"] or "unknown")
        entry["surfaces"][surface] = entry["surfaces"].get(surface, 0) + 1
        signal = str(row["signal"])
        entry["signals"][signal] = entry["signals"].get(signal, 0) + 1
        if entry["last"] is None or str(row["asked_at"]) > entry["last"]:
            entry["last"] = str(row["asked_at"])
    return {
        gap_id: {
            "asks": entry["asks"],
            "sessions": len(entry["askers"]),
            "surfaces": dict(sorted(entry["surfaces"].items())),
            "signals": dict(sorted(entry["signals"].items())),
            "last_asked": entry["last"],
        }
        for gap_id, entry in totals.items()
    }


def add_event(
    state: Any,
    *,
    event_id: str,
    gap_id: str,
    kb_id: str,
    at: str,
    actor: str | None,
    action: str,
    detail: dict[str, Any] | None = None,
) -> None:
    state.execute(
        """INSERT INTO knowledge_gap_events(id, gap_id, kb_id, at, actor, action, detail_json)
           VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
        (event_id, gap_id, kb_id, at, actor, action, json.dumps(detail or {}, sort_keys=True)),
    )


def events(state: Any, gap_id: str, limit: int = 200) -> list[dict[str, Any]]:
    return [
        {**dict(row), "detail": _loads(row["detail_json"], {})} | {"detail_json": None}
        for row in state.rows(
            """SELECT id, at, actor, action, detail_json FROM knowledge_gap_events
               WHERE gap_id=? ORDER BY at, id LIMIT ?""",
            (gap_id, int(limit)),
        )
    ]


def add_feedback(state: Any, feedback: dict[str, Any]) -> None:
    state.execute(
        """INSERT INTO answer_feedback(
               id, kb_id, interaction_id, verdict, question, reason, principal,
               session_id, modality, created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
        (
            feedback["id"],
            feedback["kb_id"],
            feedback.get("interaction_id"),
            feedback["verdict"],
            feedback["question"],
            feedback.get("reason"),
            feedback.get("principal"),
            feedback.get("session_id"),
            feedback.get("modality"),
            feedback["created_at"],
        ),
    )


def feedback_since(state: Any, kb_id: str, since: str, limit: int) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            """SELECT id, interaction_id, verdict, question, reason, principal, session_id,
                      modality, created_at
               FROM answer_feedback WHERE kb_id=? AND created_at >= ?
               ORDER BY created_at, id LIMIT ?""",
            (kb_id, since, int(limit)),
        )
    ]


def observations_since(state: Any, kb_id: str, since: str, limit: int) -> list[dict[str, Any]]:
    """Ledger rows that may say a question went unanswered.

    A search that returned nothing, or an answer (its row carries an
    ``answer`` annotation). Read oldest first so a capped pass resumes where it
    stopped.
    """

    return [
        dict(row)
        for row in state.rows(
            """SELECT id, operation, modality, principal, session_id, started_at,
                      query_text, result_count, attributes_json
               FROM interaction_events
               WHERE kb_id=? AND started_at >= ? AND query_text IS NOT NULL
                 AND query_text <> ''
                 AND (result_count = 0 OR attributes_json LIKE '%"answer"%')
               ORDER BY started_at, id LIMIT ?""",
            (kb_id, since, int(limit)),
        )
    ]
