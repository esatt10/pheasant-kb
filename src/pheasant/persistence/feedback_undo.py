from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

SCHEMA = """
-- An answer marked unanswered by mistake, and the web pages an answer brought in
-- (`persistence/feedback_undo.py`).
CREATE TABLE IF NOT EXISTS feedback_withdrawals (
  feedback_id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  person TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS answer_web_pages (
  kb_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  relative_path TEXT NOT NULL,
  url TEXT NOT NULL,
  answer_id TEXT,
  question TEXT NOT NULL,
  person TEXT,
  state TEXT NOT NULL,
  feedback_id TEXT,
  added_at TEXT NOT NULL,
  changed_at TEXT NOT NULL,
  PRIMARY KEY (source_id, relative_path)
);
CREATE INDEX IF NOT EXISTS idx_answer_web_pages_answer ON answer_web_pages(kb_id, answer_id);
"""
REQUIRED_COLUMNS = {"feedback_withdrawals": "created_at", "answer_web_pages": "changed_at"}
KEPT, LEFT_OUT = "kept", "left_out"


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def withdraw(state: Any, kb_id: str, feedback_id: str, person: str | None) -> bool:
    return bool(
        state.execute_returning(
            "INSERT INTO feedback_withdrawals(feedback_id, kb_id, person, created_at) "
            "VALUES(?,?,?,?) ON CONFLICT(feedback_id) DO NOTHING RETURNING feedback_id",
            (feedback_id, kb_id, person, now()),
        )
    )


def marks(state: Any, kb_id: str, where: str, params: tuple[Any, ...], limit: int) -> list[dict]:
    return [
        dict(row)
        for row in state.rows(
            "SELECT f.id, f.interaction_id, f.question, f.reason, f.principal, f.session_id, "
            "f.modality, f.created_at, w.created_at AS undone_at, w.person AS undone_by, "
            "(SELECT a.gap_id FROM knowledge_gap_asks a WHERE a.kb_id=f.kb_id "
            "AND a.ask_id='fb:'||f.id LIMIT 1) AS gap_id "
            "FROM answer_feedback f LEFT JOIN feedback_withdrawals w ON w.feedback_id=f.id "
            f"WHERE f.kb_id=? AND f.verdict='not_answered'{where} "
            "ORDER BY f.created_at DESC, f.id LIMIT ?",
            (kb_id, *params, limit),
        )
    ]


def brought(
    state: Any,
    kb_id: str,
    source_id: str,
    pages: dict[str, str],
    answer_id: str | None,
    question: str,
    person: str | None,
) -> None:
    at = now()
    for url, path in pages.items():
        state.execute(
            "INSERT INTO answer_web_pages(kb_id, source_id, relative_path, url, answer_id, "
            "question, person, state, added_at, changed_at) VALUES(?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(source_id, relative_path) DO NOTHING",
            (kb_id, source_id, path, url, answer_id, question, person, KEPT, at, at),
        )


def pages_of(
    state: Any, kb_id: str, answer_id: str | None, question: str, person: str | None
) -> list[dict[str, Any]]:
    columns = "source_id, relative_path, url, answer_id, state"
    if answer_id:
        found = state.rows(
            f"SELECT {columns} FROM answer_web_pages WHERE kb_id=? AND answer_id=? AND state=?",
            (kb_id, answer_id, KEPT),
        )
        if found:
            return [dict(row) for row in found]
    rows = state.rows(
        f"SELECT {columns} FROM answer_web_pages WHERE kb_id=? AND question=? AND state=? "
        "AND person IS NOT DISTINCT FROM ? AND answer_id IS NULL",
        (kb_id, question, KEPT, person),
    )
    return [dict(row) for row in rows]


def pages_left_out(state: Any, feedback_id: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            "SELECT source_id, relative_path, url FROM answer_web_pages "
            "WHERE feedback_id=? AND state=?",
            (feedback_id, LEFT_OUT),
        )
    ]


def set_state(state: Any, pages: list[dict[str, Any]], value: str, feedback_id: str | None) -> None:
    for page in pages:
        state.execute(
            "UPDATE answer_web_pages SET state=?, feedback_id=?, changed_at=? "
            "WHERE source_id=? AND relative_path=?",
            (value, feedback_id, now(), page["source_id"], page["relative_path"]),
        )
