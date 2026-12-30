from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from pheasant.persistence import workspace_scope
from pheasant.persistence.agent_records import _home, _reach, now

SCHEMA = """
-- Steps a person keeps and runs by name. Every save adds a version.
CREATE TABLE IF NOT EXISTS action_sets (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL DEFAULT '',
  owner TEXT NOT NULL,
  slug TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  shared_kb TEXT,
  on_card INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT 'active',
  runs INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  last_run_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_action_sets_slug
  ON action_sets(workspace_id, owner, slug) WHERE state = 'active';
CREATE INDEX IF NOT EXISTS idx_action_sets_shared ON action_sets(shared_kb)
  WHERE shared_kb IS NOT NULL;
CREATE TABLE IF NOT EXISTS action_set_versions (
  set_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  name TEXT NOT NULL,
  about TEXT NOT NULL DEFAULT '',
  tab TEXT NOT NULL DEFAULT '',
  steps_json TEXT NOT NULL,
  actions_json TEXT NOT NULL DEFAULT '{}',
  made_by TEXT NOT NULL,
  made_at TEXT NOT NULL,
  PRIMARY KEY (set_id, version)
);
"""

REQUIRED_COLUMNS = {"action_sets": "last_run_at", "action_set_versions": "actions_json"}
ACTIVE, AWAY = "active", "away"
_READ = (
    "SELECT s.*, v.name, v.about, v.tab, v.steps_json, v.actions_json, v.made_by, v.made_at "
    "FROM action_sets s JOIN action_set_versions v ON v.set_id=s.id AND v.version=s.version "
)


class NameTaken(Exception):
    pass


class TooManySets(Exception):
    pass


def _decode(row: Mapping[str, Any]) -> dict[str, Any]:
    held = dict(row)
    held["steps"] = json.loads(held.pop("steps_json") or "[]")
    held["actions"] = json.loads(held.pop("actions_json") or "{}")
    if "on_card" in held:
        held["on_card"] = bool(held["on_card"])
    return held


def seen(
    state: Any, principals: Iterable[str], bases: Iterable[str], away: bool = False
) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        rows = state.rows(
            f"{_READ} WHERE s.state=? AND (s.workspace_id=? OR ?) "
            "AND (s.owner = ANY(?::text[]) OR (s.state='active' AND s.shared_kb = ANY(?::text[]))) "
            "ORDER BY v.name, s.id",
            (AWAY if away else ACTIVE, *_reach(), list(principals), list(bases)),
        )
    return [_decode(row) for row in rows]


def get(state: Any, set_id: str) -> dict[str, Any] | None:
    with workspace_scope.pool():
        rows = state.rows(f"{_READ} WHERE s.id=? AND (s.workspace_id=? OR ?)", (set_id, *_reach()))
    return _decode(rows[0]) if rows else None


def versions(state: Any, set_id: str) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM action_set_versions WHERE set_id=? ORDER BY version DESC", (set_id,)
        )
    return [_decode(row) for row in rows]


def _keep_version(state: Any, set_id: str, version: int, values: Mapping[str, Any]) -> None:
    state.conn.execute(
        "INSERT INTO action_set_versions(set_id, version, name, about, tab, steps_json, "
        "actions_json, made_by, made_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (
            *(set_id, version, values["name"], values["about"], values["tab"]),
            *(json.dumps(values["steps"]), json.dumps(values["actions"])),
            *(values["made_by"], now()),
        ),
    )


def add(state: Any, owner: str, slug: str, values: Mapping[str, Any], most: int) -> str:
    set_id, moment = f"set_{uuid.uuid4().hex[:20]}", now()
    with workspace_scope.pool(), state.conn:
        state.rows("SELECT pg_advisory_xact_lock(hashtext(?))", (f"action-sets:{_home()}:{owner}",))
        held = state.rows(
            "SELECT COUNT(*) AS n FROM action_sets "
            "WHERE workspace_id=? AND owner=? AND state='active'",
            (_home(), owner),
        )
        if int(held[0]["n"]) >= most:
            raise TooManySets
        made = state.rows(
            "INSERT INTO action_sets(id, workspace_id, owner, slug, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?) "
            "ON CONFLICT (workspace_id, owner, slug) WHERE state = 'active' DO NOTHING "
            "RETURNING id",
            (set_id, _home(), owner, slug, moment, moment),
        )
        if not made:
            raise NameTaken
        _keep_version(state, set_id, 1, values)
    return set_id


def edit(state: Any, set_id: str, version: int, slug: str, values: Mapping[str, Any]) -> bool:
    with workspace_scope.pool(), state.conn:
        taken = state.rows(
            "SELECT 1 FROM action_sets o JOIN action_sets s ON s.id=? "
            "WHERE o.workspace_id=s.workspace_id AND o.owner=s.owner AND o.slug=? "
            "AND o.state='active' AND o.id<>s.id",
            (set_id, slug),
        )
        if taken:
            raise NameTaken
        changed = state.rows(
            "UPDATE action_sets SET version=version+1, slug=?, updated_at=? "
            "WHERE id=? AND version=? AND state='active' RETURNING version",
            (slug, now(), set_id, version),
        )
        if not changed:
            return False
        _keep_version(state, set_id, int(changed[0]["version"]), values)
    return True


def _set(state: Any, set_id: str, change: str, *values: Any) -> bool:
    with workspace_scope.pool():
        return bool(
            state.execute_returning(
                f"UPDATE action_sets SET {change}, updated_at=? WHERE id=? RETURNING id",
                (*values, now(), set_id),
            )
        )


def share(state: Any, set_id: str, kb_id: str | None) -> bool:
    return _set(state, set_id, "shared_kb=?", kb_id)


def put_on_card(state: Any, set_id: str, on: bool) -> bool:
    return _set(state, set_id, "on_card=?", int(on))


def put_away(state: Any, set_id: str) -> bool:
    return _set(state, set_id, "state='away', shared_kb=NULL, on_card=0")


def bring_back(state: Any, set_id: str) -> bool:
    with workspace_scope.pool(), state.conn:
        clash = state.rows(
            "SELECT 1 FROM action_sets o JOIN action_sets s ON s.id=? "
            "WHERE o.workspace_id=s.workspace_id AND o.owner=s.owner AND o.slug=s.slug "
            "AND o.state='active' AND o.id<>s.id",
            (set_id,),
        )
    if clash:
        raise NameTaken
    return _set(state, set_id, "state='active'")


def ran(state: Any, set_id: str) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE action_sets SET runs=runs+1, last_run_at=? WHERE id=?", (now(), set_id)
        )
