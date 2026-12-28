from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

SCHEMA = """
-- What people corrected (`persistence/corrections.py`). Append-only: undoing or accepting one is
-- another row, so any past moment can be read back from created_at.
CREATE TABLE IF NOT EXISTS corrections (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  refers TEXT,
  subject_key TEXT NOT NULL,
  question TEXT,
  wrong TEXT,
  correct TEXT,
  source_id TEXT,
  relative_path TEXT,
  artifact_id TEXT,
  documents_json TEXT,
  target_json TEXT,
  note TEXT,
  person TEXT,
  channel TEXT,
  answer_id TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_corrections_kb ON corrections(kb_id, created_at);
"""
REQUIRED_COLUMNS = {"corrections": "answer_id"}
CORRECTION, PROPOSAL, ACCEPT, UNDO = "correction", "proposal", "accept", "undo"
ACTIVE, PROPOSED, UNDONE, REPLACED = "active", "proposed", "undone", "replaced"
STATES = (ACTIVE, PROPOSED, REPLACED, UNDONE)
COLUMNS = (
    *("id", "kb_id", "kind", "refers", "subject_key", "question", "wrong", "correct"),
    *("source_id", "relative_path", "artifact_id", "documents_json", "target_json", "note"),
    *("person", "channel", "answer_id", "created_at"),
)
_FIXED = ", ".join(COLUMNS)
_FUNCTION = f"""CREATE OR REPLACE FUNCTION pheasant_corrections_append_only() RETURNS trigger
LANGUAGE plpgsql AS $fn$
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF ({", ".join(f"NEW.{c}" for c in COLUMNS)}) IS NOT DISTINCT FROM
       ({", ".join(f"OLD.{c}" for c in COLUMNS)}) THEN
      RETURN NEW;
    END IF;
  END IF;
  RAISE EXCEPTION 'corrections is append-only';
END
$fn$"""
_TRIGGERS = {
    "corrections_append_only": "BEFORE UPDATE OR DELETE ON corrections FOR EACH ROW",
    "corrections_no_truncate": "BEFORE TRUNCATE ON corrections FOR EACH STATEMENT",
}


def protect(store: Any) -> None:
    if not store.backend.table_columns("corrections"):
        return
    present = {
        str(row["tgname"])
        for row in store.rows(
            "SELECT t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "WHERE c.relname = 'corrections' AND NOT t.tgisinternal"
        )
    }
    if set(_TRIGGERS) <= present:
        return
    store.conn.execute(_FUNCTION)
    for name, when in _TRIGGERS.items():
        store.conn.execute(
            f"CREATE OR REPLACE TRIGGER {name} {when} "
            "EXECUTE FUNCTION pheasant_corrections_append_only()"
        )
    store.conn.commit()


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def append(store: Any, kb_id: str, kind: str, subject_key: str, **values: Any) -> str:
    row = dict.fromkeys(COLUMNS)
    row.update(values, kb_id=kb_id, kind=kind, subject_key=subject_key)
    row["id"] = row["id"] or uuid.uuid4().hex
    row["created_at"] = now()
    store.execute(
        f"INSERT INTO corrections({_FIXED}) VALUES({', '.join('?' for _ in COLUMNS)})",
        tuple(row[column] for column in COLUMNS),
    )
    return str(row["id"])


def _loads(value: Any, default: Any) -> Any:
    try:
        return json.loads(value) if value else default
    except ValueError:
        return default


def _entry(row: dict[str, Any]) -> dict[str, Any]:
    entry = {key: row[key] for key in COLUMNS if key not in {"documents_json", "target_json"}}
    entry["documents"] = _loads(row["documents_json"], [])
    entry["target"] = _loads(row["target_json"], None)
    entry["state"] = PROPOSED if row["kind"] == PROPOSAL else ACTIVE
    entry["since"] = None if row["kind"] == PROPOSAL else row["created_at"]
    entry["until"] = None
    entry["ended_by"] = None
    return entry


def fold(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row["kind"] in (CORRECTION, PROPOSAL):
            entries[str(row["id"])] = _entry(row)
            continue
        held = entries.get(str(row["refers"]))
        if held is None or held["state"] == UNDONE:
            continue
        if row["kind"] == ACCEPT and held["state"] == PROPOSED:
            held.update(state=ACTIVE, since=row["created_at"], accepted_by=row["person"])
        elif row["kind"] == UNDO:
            held.update(state=UNDONE, until=row["created_at"], ended_by=row["person"])
            if row["note"]:
                held["undo_note"] = row["note"]
    latest: dict[str, dict[str, Any]] = {}
    for entry in entries.values():
        if entry["state"] != ACTIVE:
            continue
        before = latest.get(entry["subject_key"])
        if before is not None:
            older, newer = sorted((before, entry), key=lambda item: item["since"])
            older.update(state=REPLACED, until=newer["since"], replaced_by=newer["id"])
            entry = newer
        latest[entry["subject_key"]] = entry
    return sorted(entries.values(), key=lambda item: item["created_at"], reverse=True)


def entries(store: Any, kb_id: str, as_of: str | None = None) -> list[dict[str, Any]]:
    where, params = "kb_id=?", [kb_id]
    if as_of:
        where += " AND created_at<=?"
        params.append(as_of)
    rows = store.rows(
        f"SELECT {_FIXED} FROM corrections WHERE {where} ORDER BY created_at, id", tuple(params)
    )
    return fold([dict(row) for row in rows])


def generation(store: Any, kb_id: str) -> str | None:
    rows = store.rows(
        "SELECT COUNT(*) AS n, MAX(created_at) AS at FROM corrections WHERE kb_id=?", (kb_id,)
    )
    return f"{rows[0]['n']}:{rows[0]['at']}" if rows and rows[0]["n"] else None
