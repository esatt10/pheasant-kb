from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

SCHEMA = """
-- The living wiki (`services/wiki.py`): which page is about what, and where it stands.
-- The page itself is a saved artifact of kind wiki.
CREATE TABLE IF NOT EXISTS wiki_pages (
  kb_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  slug TEXT NOT NULL,
  artifact_id TEXT,
  subject TEXT NOT NULL,
  title TEXT NOT NULL,
  kind TEXT NOT NULL,
  state TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  sources_json TEXT NOT NULL DEFAULT '[]',
  documents INTEGER NOT NULL DEFAULT 0,
  revision INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, slug)
);
CREATE INDEX IF NOT EXISTS idx_wiki_pages_artifact ON wiki_pages(artifact_id);
-- What each knowledge base's wiki has still to do. One row, so a thousand changes are one run.
CREATE TABLE IF NOT EXISTS wiki_work (
  kb_id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  changed_json TEXT NOT NULL DEFAULT '{}',
  build TEXT NOT NULL DEFAULT '',
  build_json TEXT NOT NULL DEFAULT '{}',
  plan_json TEXT NOT NULL DEFAULT '{}',
  state TEXT NOT NULL DEFAULT 'idle',
  progress_json TEXT NOT NULL DEFAULT '{}',
  first_built_at TEXT,
  hidden_at TEXT,
  wait_until TEXT,
  tries INTEGER NOT NULL DEFAULT 0,
  runs INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL
);
"""

REQUIRED_COLUMNS = {"wiki_pages": "revision", "wiki_work": "wait_until"}

PUBLISHED, HELD, SKIPPED = "published", "held", "skipped"
RETIRED, DROPPED, REMOVED = "retired", "dropped", "removed"
SET_ASIDE = "set_aside"
FIRST, ASKED = "first", "asked"
IDLE, WAITING, RUNNING, PAUSED = "idle", "waiting", "running", "paused"
HIDDEN = "hidden"


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _page(row: Any) -> dict[str, Any]:
    held = dict(row)
    held["sources"] = json.loads(held.pop("sources_json") or "[]")
    return held


def pages(state: Any, kb_id: str, *states: str) -> list[dict[str, Any]]:
    marks = ",".join("?" for _ in states)
    where = f" AND state IN ({marks})" if states else ""
    rows = state.rows(
        f"SELECT * FROM wiki_pages WHERE kb_id=?{where} ORDER BY documents DESC, slug",
        (kb_id, *states),
    )
    return [_page(row) for row in rows]


def page(state: Any, kb_id: str, slug: str) -> dict[str, Any] | None:
    rows = state.rows("SELECT * FROM wiki_pages WHERE kb_id=? AND slug=?", (kb_id, slug))
    return _page(rows[0]) if rows else None


def put(conn: Any, row: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO wiki_pages(kb_id, source_id, slug, artifact_id, subject, title, kind, state, "
        "reason, sources_json, documents, revision, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(kb_id, slug) DO UPDATE SET "
        "artifact_id=excluded.artifact_id, title=excluded.title, state=excluded.state, "
        "reason=excluded.reason, sources_json=excluded.sources_json, "
        "documents=excluded.documents, revision=excluded.revision, updated_at=excluded.updated_at",
        (
            row["kb_id"],
            row["source_id"],
            row["slug"],
            row.get("artifact_id"),
            row["subject"],
            row["title"],
            row["kind"],
            row["state"],
            row.get("reason") or "",
            json.dumps(row.get("sources") or []),
            int(row.get("documents") or 0),
            int(row.get("revision") or 0),
            now(),
        ),
    )


def set_state(state: Any, kb_id: str, slug: str, to: str, reason: str = "") -> None:
    state.execute(
        "UPDATE wiki_pages SET state=?, reason=?, updated_at=? WHERE kb_id=? AND slug=?",
        (to, reason, now(), kb_id, slug),
    )


def _work(row: Any) -> dict[str, Any]:
    held = dict(row)
    for name in ("changed", "build", "plan", "progress"):
        key = "build_with" if name == "build" else name
        held[key] = json.loads(held.pop(f"{name}_json"))
    return held


def work(state: Any, kb_id: str) -> dict[str, Any]:
    rows = state.rows("SELECT * FROM wiki_work WHERE kb_id=?", (kb_id,))
    if rows:
        return _work(rows[0])
    return {
        "kb_id": kb_id,
        "changed": {},
        "build": "",
        "build_with": {},
        "plan": {},
        "state": IDLE,
        "progress": {},
        "first_built_at": None,
        "hidden_at": None,
        "wait_until": None,
        "tries": 0,
        "runs": 0,
    }


def due(state: Any) -> list[dict[str, Any]]:
    rows = state.rows(
        "SELECT * FROM wiki_work WHERE state<>? AND hidden_at IS NULL "
        "AND (changed_json<>'{}' OR build<>'') AND (wait_until IS NULL OR wait_until<=?) "
        "ORDER BY updated_at, kb_id",
        (PAUSED, now()),
    )
    return [_work(row) for row in rows]


def _held(state: Any, kb_id: str, source_id: str) -> dict[str, Any]:
    state.conn.execute(
        "INSERT INTO wiki_work(kb_id, source_id, updated_at) VALUES(?,?,?) "
        "ON CONFLICT(kb_id) DO NOTHING",
        (kb_id, source_id, now()),
    )
    return _work(state.rows("SELECT * FROM wiki_work WHERE kb_id=? FOR UPDATE", (kb_id,))[0])


def note_changes(state: Any, kb_id: str, source_id: str, changed: set[str]) -> None:
    with state.conn:
        held = _held(state, kb_id, source_id)
        seen = {name: int(held["changed"].get(name, 0)) + 1 for name in sorted(changed)}
        first = FIRST if not held["first_built_at"] and not held["build"] else held["build"]
        state.conn.execute(
            "UPDATE wiki_work SET changed_json=?, build=?, wait_until=NULL, updated_at=? "
            "WHERE kb_id=?",
            (json.dumps({**held["changed"], **seen}), first, now(), kb_id),
        )


def ask(state: Any, kb_id: str, source_id: str, build_with: dict[str, Any]) -> None:
    with state.conn:
        held = _held(state, kb_id, source_id)
        state.conn.execute(
            "UPDATE wiki_work SET build=?, build_json=?, state=?, wait_until=NULL, updated_at=? "
            "WHERE kb_id=?",
            (
                ASKED,
                json.dumps(build_with),
                WAITING if held["state"] == PAUSED else held["state"],
                now(),
                kb_id,
            ),
        )


def change(state: Any, kb_id: str, source_id: str, /, **values: Any) -> None:
    columns = {
        "changed": "changed_json",
        "plan": "plan_json",
        "progress": "progress_json",
        "build_with": "build_json",
    }
    sets, params = [], []
    for name, value in values.items():
        column = columns.get(name, name)
        sets.append(f"{column}=?")
        params.append(json.dumps(value) if name in columns else value)
    with state.conn:
        _held(state, kb_id, source_id)
        state.conn.execute(
            f"UPDATE wiki_work SET {', '.join(sets)}, updated_at=? WHERE kb_id=?",
            (*params, now(), kb_id),
        )


def put_off(state: Any, kb_id: str, until: str) -> None:
    state.execute(
        "UPDATE wiki_work SET wait_until=?, tries=tries+1, updated_at=? WHERE kb_id=?",
        (until, now(), kb_id),
    )


def unseen(state: Any, configured: str) -> list[str]:
    rows = state.rows(
        "SELECT kb_id FROM knowledge_base_lifecycle WHERE status='active' "
        "AND kb_id NOT IN (SELECT kb_id FROM wiki_work) ORDER BY kb_id"
    )
    own = state.rows("SELECT 1 AS one FROM wiki_work WHERE kb_id=?", (configured,))
    return [*([] if own else [configured]), *(str(row["kb_id"]) for row in rows)]


def done(
    state: Any,
    kb_id: str,
    *,
    changed: dict[str, int],
    build: str,
    progress: dict[str, Any],
    wait_until: str | None = None,
) -> None:
    with state.conn:
        held = _work(state.rows("SELECT * FROM wiki_work WHERE kb_id=? FOR UPDATE", (kb_id,))[0])
        again = wait_until is not None
        left = {n: c for n, c in held["changed"].items() if again or changed.get(n) != c}
        first = now() if build == FIRST and not held["first_built_at"] else held["first_built_at"]
        state.conn.execute(
            "UPDATE wiki_work SET changed_json=?, build=?, build_json=?, progress_json=?, state=?, "
            "first_built_at=?, wait_until=?, tries=?, runs=runs+1, updated_at=? WHERE kb_id=?",
            (
                json.dumps(left),
                "" if held["build"] == build else held["build"],
                "{}" if held["build"] == build else json.dumps(held["build_with"]),
                json.dumps(progress),
                IDLE if held["state"] != PAUSED else PAUSED,
                first,
                wait_until if left else None,
                held["tries"] + 1 if again else 0,
                now(),
                kb_id,
            ),
        )
