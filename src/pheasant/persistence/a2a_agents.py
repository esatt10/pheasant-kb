from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence.a2a_store import iso

TRUSTED, QUARANTINED = "trusted", "quarantined"
REPLY_COLUMNS = (
    "kb_id",
    "source_name",
    "item_id",
    "principal",
    "agent_name",
    "question",
    "state",
    "title",
    "content",
    "remote_task_id",
    "remote_context_id",
    "replied_at",
)


def _card(row: Any) -> dict[str, Any]:
    found = dict(row)
    for name in ("interface", "card", "findings", "judge"):
        found[name] = json.loads(found.pop(f"{name}_json") or "null")
    return found


def card(state: Any, source_name: str) -> dict[str, Any] | None:
    rows = state.rows("SELECT * FROM a2a_cards WHERE source_name=?", (source_name,))
    return _card(rows[0]) if rows else None


def cards_before(state: Any, before: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = state.rows(
        "SELECT * FROM a2a_cards WHERE checked_at<? ORDER BY checked_at LIMIT ?", (before, limit)
    )
    return [_card(row) for row in rows]


def save_card(state: Any, row: dict[str, Any]) -> None:
    now = iso()
    state.execute(
        "INSERT INTO a2a_cards(source_name, kb_id, card_url, card_sha256, status, agent_name, "
        "interface_json, card_json, findings_json, judge_json, decided_by, checked_at, "
        "updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(source_name) DO UPDATE SET kb_id=excluded.kb_id, "
        "card_url=excluded.card_url, card_sha256=excluded.card_sha256, status=excluded.status, "
        "agent_name=excluded.agent_name, interface_json=excluded.interface_json, "
        "card_json=excluded.card_json, findings_json=excluded.findings_json, "
        "judge_json=excluded.judge_json, decided_by=excluded.decided_by, "
        "checked_at=excluded.checked_at, updated_at=excluded.updated_at",
        (
            row["source_name"],
            row["kb_id"],
            row["card_url"],
            row["card_sha256"],
            row["status"],
            row.get("agent_name"),
            json.dumps(row.get("interface")),
            json.dumps(row.get("card"), ensure_ascii=False),
            json.dumps(row.get("findings") or [], ensure_ascii=False),
            json.dumps(row.get("judge") or {}, ensure_ascii=False),
            row.get("decided_by"),
            now,
            now,
        ),
    )


def touch_card(state: Any, source_name: str) -> None:
    state.execute("UPDATE a2a_cards SET checked_at=? WHERE source_name=?", (iso(), source_name))


def forget(state: Any, source_name: str) -> None:
    state.execute("DELETE FROM a2a_cards WHERE source_name=?", (source_name,))
    state.execute("DELETE FROM a2a_replies WHERE source_name=?", (source_name,))


def save_reply(state: Any, row: dict[str, Any]) -> None:
    marks = ",".join("?" for _ in REPLY_COLUMNS)
    updates = ", ".join(f"{name}=excluded.{name}" for name in REPLY_COLUMNS[3:])
    state.execute(
        f"INSERT INTO a2a_replies({', '.join(REPLY_COLUMNS)}) VALUES({marks}) "
        f"ON CONFLICT(kb_id, source_name, item_id) DO UPDATE SET {updates}",
        tuple(row.get(name) for name in REPLY_COLUMNS),
    )


def reply(state: Any, source_name: str, item_id: str) -> dict[str, Any] | None:
    rows = state.rows(
        "SELECT * FROM a2a_replies WHERE source_name=? AND item_id=?", (source_name, item_id)
    )
    return dict(rows[0]) if rows else None


def waiting(state: Any, kb_id: str, principal: str) -> list[dict[str, Any]]:
    rows = state.rows(
        "SELECT * FROM a2a_replies WHERE kb_id=? AND principal=? AND state IN (?,?) "
        "ORDER BY replied_at DESC LIMIT 50",
        (kb_id, principal, "TASK_STATE_INPUT_REQUIRED", "TASK_STATE_AUTH_REQUIRED"),
    )
    return [dict(row) for row in rows]


def prune_replies(state: Any, days: int) -> None:
    before = iso(datetime.now(UTC) - timedelta(days=days))
    state.execute("DELETE FROM a2a_replies WHERE replied_at<?", (before,))
