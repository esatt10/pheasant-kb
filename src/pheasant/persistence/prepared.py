from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import workspace_scope

SCHEMA = """
-- Who asked for work that runs later, and the sign-in it runs with (checked again each run).
CREATE TABLE IF NOT EXISTS agent_people (
  kb_id TEXT NOT NULL,
  principal TEXT NOT NULL,
  always_on INTEGER NOT NULL DEFAULT 0,
  identity_json TEXT NOT NULL DEFAULT '{}',
  updated_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, principal)
);
-- Work prepared for one person. Nothing in it happens until they use it.
CREATE TABLE IF NOT EXISTS prepared_items (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  person TEXT NOT NULL,
  kind TEXT NOT NULL,
  subject TEXT NOT NULL,
  subject_version TEXT NOT NULL DEFAULT '',
  version INTEGER NOT NULL DEFAULT 1,
  place TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'open',
  title TEXT NOT NULL,
  summary TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT '',
  request_json TEXT NOT NULL DEFAULT '{}',
  sources_json TEXT NOT NULL DEFAULT '[]',
  deadline TEXT,
  job_id TEXT,
  created_at TEXT NOT NULL,
  opened_at TEXT,
  finished_at TEXT,
  UNIQUE (kb_id, person, kind, subject, subject_version)
);
CREATE INDEX IF NOT EXISTS idx_prepared_items_person
  ON prepared_items(kb_id, person, state, created_at);
-- What became of each item, shown or held back to compare.
CREATE TABLE IF NOT EXISTS prepared_outcomes (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  item_id TEXT NOT NULL,
  person TEXT NOT NULL,
  kind TEXT NOT NULL,
  place TEXT NOT NULL,
  outcome TEXT NOT NULL,
  at TEXT NOT NULL,
  UNIQUE (item_id, outcome)
);
CREATE INDEX IF NOT EXISTS idx_prepared_outcomes_kind
  ON prepared_outcomes(kb_id, person, kind, at);
"""

REQUIRED_COLUMNS = {
    "agent_people": "identity_json",
    "prepared_items": "subject_version",
    "prepared_outcomes": "place",
}
READY, DIGEST, QUIET, HELD = "ready", "digest", "quiet", "held"
OPEN, USED, EDITED, NOT_USEFUL = "open", "used", "edited", "not_useful"
IGNORED, TOO_LATE, THEMSELVES, NOT_SURE = "ignored", "too_late", "did_it_themselves", "not_sure"
LAPSED = "lapsed"


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def ago(**span: float) -> str:
    return (datetime.now(UTC) - timedelta(**span)).isoformat(timespec="microseconds")


def lock(state: Any, kb_id: str, person: str) -> None:
    digest = hashlib.sha256(f"prepared|{kb_id}|{person}".encode()).digest()[:8]
    state.conn.execute(
        "SELECT pg_advisory_xact_lock(?)", (int.from_bytes(digest, "big", signed=True),)
    )


def decoded(row: Any) -> dict[str, Any]:
    found = dict(row)
    found["request"] = json.loads(found.pop("request_json") or "{}")
    found["sources"] = json.loads(found.pop("sources_json") or "[]")
    return found


def items(
    state: Any, kb_id: str, person: str, *, states: tuple[str, ...] = (OPEN,), limit: int = 100
) -> list[dict[str, Any]]:
    return [
        decoded(row)
        for row in state.rows(
            "SELECT * FROM prepared_items WHERE kb_id=? AND person=? AND state = ANY(?::text[]) "
            "ORDER BY created_at DESC, id LIMIT ?",
            (kb_id, person, list(states), limit),
        )
    ]


def item(state: Any, item_id: str, person: str) -> dict[str, Any] | None:
    rows = state.rows("SELECT * FROM prepared_items WHERE id=? AND person=?", (item_id, person))
    return decoded(rows[0]) if rows else None


def ready_since(state: Any, kb_id: str, person: str, since: str) -> int:
    rows = state.rows(
        "SELECT COUNT(*) AS n FROM prepared_items WHERE kb_id=? AND person=? AND place='ready' "
        "AND created_at>=? AND deadline IS NULL",
        (kb_id, person, since),
    )
    return int(rows[0]["n"])


def add(state: Any, values: dict[str, Any]) -> str | None:
    item_id = f"pi-{uuid.uuid4().hex[:24]}"
    rows = state.rows(
        "INSERT INTO prepared_items(id, kb_id, person, kind, subject, subject_version, place, "
        "title, summary, why, request_json, sources_json, deadline, job_id, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(kb_id, person, kind, subject, subject_version) DO NOTHING RETURNING id",
        (
            item_id,
            values["kb_id"],
            values["person"],
            values["kind"],
            values["subject"],
            values["subject_version"],
            values["place"],
            values["title"][:300],
            values["summary"][:2000],
            values["why"][:600],
            json.dumps(values.get("request") or {}, sort_keys=True, default=str),
            json.dumps(values.get("sources") or [], default=str),
            values.get("deadline"),
            values.get("job_id"),
            now(),
        ),
    )
    return item_id if rows else None


def finish(state: Any, held: dict[str, Any], outcome: str) -> bool:
    at = now()
    with state.conn:
        rows = state.rows(
            "UPDATE prepared_items SET state=?, finished_at=? WHERE id=? AND state='open' "
            "RETURNING id",
            (outcome, at, held["id"]),
        )
        if rows:
            state.conn.execute(
                "INSERT INTO prepared_outcomes(id, kb_id, item_id, person, kind, place, outcome, "
                "at) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(item_id, outcome) DO NOTHING",
                (
                    f"po-{uuid.uuid4().hex[:24]}",
                    held["kb_id"],
                    held["id"],
                    held["person"],
                    held["kind"],
                    held["place"],
                    outcome,
                    at,
                ),
            )
    return bool(rows)


def lapse(state: Any, kb_id: str, person: str, kind: str, subject: str) -> int:
    rows = state.rows(
        "SELECT * FROM prepared_items WHERE kb_id=? AND person=? AND kind=? AND subject=? "
        "AND state='open' FOR UPDATE",
        (kb_id, person, kind, subject),
    )
    return sum(finish(state, decoded(row), LAPSED) for row in rows)


def last_outcomes(state: Any, kb_id: str, person: str, kind: str, limit: int) -> list[str]:
    rows = state.rows(
        "SELECT outcome FROM prepared_outcomes WHERE kb_id=? AND person=? AND kind=? "
        "AND place<>'held' AND outcome<>'lapsed' ORDER BY at DESC, id LIMIT ?",
        (kb_id, person, kind, limit),
    )
    return [str(row["outcome"]) for row in rows]


def tally(state: Any, kb_id: str, since: str, person: str | None = None) -> list[dict[str, Any]]:
    clause, params = (" AND person=?", (person,)) if person else ("", ())
    return [
        dict(row)
        for row in state.rows(
            "SELECT kind, place, outcome, COUNT(*) AS n FROM prepared_outcomes "
            f"WHERE kb_id=? AND at>=?{clause} GROUP BY kind, place, outcome",
            (kb_id, since, *params),
        )
    ]


def person_row(state: Any, kb_id: str, principal: str) -> dict[str, Any] | None:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM agent_people WHERE kb_id=? AND principal=?", (kb_id, principal)
        )
    return dict(rows[0]) if rows else None


def people_on(state: Any, kb_id: str, principals: list[str]) -> set[str]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT principal FROM agent_people WHERE kb_id=? AND always_on=1 "
            "AND principal = ANY(?::text[])",
            (kb_id, sorted(set(principals))),
        )
    return {str(row["principal"]) for row in rows}


def keep_person(
    state: Any, kb_id: str, principal: str, identity: dict[str, Any], always_on: bool | None
) -> None:
    with workspace_scope.pool():
        state.execute(
            "INSERT INTO agent_people(kb_id, principal, always_on, identity_json, updated_at) "
            "VALUES(?,?,?,?,?) ON CONFLICT(kb_id, principal) DO UPDATE SET "
            "always_on=CASE WHEN ? THEN excluded.always_on ELSE agent_people.always_on END, "
            "identity_json=excluded.identity_json, updated_at=excluded.updated_at",
            (
                kb_id,
                principal,
                int(bool(always_on)),
                json.dumps(identity, sort_keys=True),
                now(),
                always_on is not None,
            ),
        )
