"""The sensitive content guard's tables, as DDL, and the store over them.

Kept beside the module that owns them (``security/content_guard.py`` decides,
``services/content_guard.py`` serves) the way ``answer_tables.py`` is, appended
to :data:`pheasant.persistence.schema.CORE_SCHEMA` and named in `StateStore`'s
``required`` map through ``REQUIRED_COLUMNS`` so an upgraded Postgres region
gets them (CLAUDE.md §6, the first trap).

No row holds a sensitive value. A finding carries a salted HMAC of it, so two
findings of one leaked key can be told apart from two different keys without
the record of a leak being a copy of it.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

GUARD_SCHEMA = """
-- One row per (document, detector, value) the guard found. ``status`` is
-- open, dismissed or released; a re-sync keeps a decision someone made.
CREATE TABLE IF NOT EXISTS guard_findings (
  kb_id TEXT NOT NULL,
  artifact_id TEXT NOT NULL,
  finding_key TEXT NOT NULL,
  source_id TEXT NOT NULL,
  relative_path TEXT NOT NULL,
  sha256 TEXT,
  detector TEXT NOT NULL,
  category TEXT NOT NULL,
  severity TEXT NOT NULL,
  action TEXT NOT NULL,
  outcome TEXT NOT NULL,
  exception TEXT,
  occurrences INTEGER NOT NULL DEFAULT 1,
  first_line INTEGER,
  value_hash TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, artifact_id, finding_key)
);
CREATE INDEX IF NOT EXISTS idx_guard_findings_status
  ON guard_findings(kb_id, status, category);
CREATE INDEX IF NOT EXISTS idx_guard_findings_source
  ON guard_findings(kb_id, source_id, relative_path);
CREATE INDEX IF NOT EXISTS idx_guard_findings_artifact
  ON guard_findings(artifact_id);
-- What someone decided about a held or blocked document: release lets this
-- exact version (``sha256``) in, still masked; a new version is checked again.
CREATE TABLE IF NOT EXISTS guard_decisions (
  kb_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  relative_path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  decision TEXT NOT NULL,
  note TEXT,
  decided_by TEXT,
  decided_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, source_id, relative_path)
);
-- The key every finding's value hash is made with, one per region.
CREATE TABLE IF NOT EXISTS guard_salt (
  id INTEGER PRIMARY KEY,
  salt TEXT NOT NULL
);
"""

REQUIRED_COLUMNS = {
    "guard_findings": "last_seen_at",
    "guard_decisions": "decided_at",
    "guard_salt": "salt",
}

#: Columns a caller reads back.
FINDING_COLUMNS = (
    "artifact_id, finding_key, source_id, relative_path, sha256, detector, category, "
    "severity, action, outcome, exception, occurrences, first_line, status, "
    "first_seen_at, last_seen_at, value_hash"
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def salt(state: Any) -> str:
    """The region's finding salt, made once."""

    rows = state.rows("SELECT salt FROM guard_salt WHERE id=1")
    if rows:
        return str(dict(rows[0])["salt"])
    made = secrets.token_hex(32)
    state.execute(
        "INSERT INTO guard_salt(id, salt) VALUES (1, ?) ON CONFLICT (id) DO NOTHING", (made,)
    )
    rows = state.rows("SELECT salt FROM guard_salt WHERE id=1")
    return str(dict(rows[0])["salt"]) if rows else made


def flagged_artifacts(state: Any, kb_id: str, source_id: str) -> set[str]:
    """Documents of a source that hold findings now: one read per sync."""

    rows = state.rows(
        "SELECT DISTINCT artifact_id FROM guard_findings WHERE kb_id=? AND source_id=?",
        (kb_id, source_id),
    )
    return {str(dict(r)["artifact_id"]) for r in rows}


def decisions(state: Any, kb_id: str, source_id: str) -> dict[str, dict[str, Any]]:
    rows = state.rows(
        "SELECT relative_path, sha256, decision FROM guard_decisions WHERE kb_id=? AND source_id=?",
        (kb_id, source_id),
    )
    return {str(dict(r)["relative_path"]): dict(r) for r in rows}


def replace_findings(
    state: Any,
    kb_id: str,
    *,
    artifact_id: str,
    source_id: str,
    relative_path: str,
    sha256: str | None,
    outcome: str,
    findings: Iterable[Any],
) -> None:
    """One document's findings now, keeping a status someone set."""

    now = _now()
    findings = list(findings)
    keys = [f.key for f in findings]
    backend = state.backend
    if keys:
        placeholders = ",".join("?" for _ in keys)
        backend.execute(
            "DELETE FROM guard_findings WHERE kb_id=? AND artifact_id=? "
            f"AND finding_key NOT IN ({placeholders})",
            (kb_id, artifact_id, *keys),
        )
    else:
        backend.execute(
            "DELETE FROM guard_findings WHERE kb_id=? AND artifact_id=?", (kb_id, artifact_id)
        )
    if findings:
        backend.executemany(
            "INSERT INTO guard_findings(kb_id, artifact_id, finding_key, source_id, "
            "relative_path, sha256, detector, category, severity, action, outcome, "
            "exception, occurrences, first_line, value_hash, status, first_seen_at, "
            "last_seen_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'open',?,?) "
            "ON CONFLICT (kb_id, artifact_id, finding_key) DO UPDATE SET "
            "sha256=excluded.sha256, action=excluded.action, outcome=excluded.outcome, "
            "exception=excluded.exception, occurrences=excluded.occurrences, "
            # A new version is a new question: a decision about the old one
            # does not carry over to it.
            "status=CASE WHEN guard_findings.sha256 IS DISTINCT FROM excluded.sha256 "
            "THEN 'open' ELSE guard_findings.status END, "
            "first_line=excluded.first_line, relative_path=excluded.relative_path, "
            "last_seen_at=excluded.last_seen_at",
            [
                (
                    kb_id,
                    artifact_id,
                    f.key,
                    source_id,
                    relative_path,
                    sha256,
                    f.detector,
                    f.category,
                    f.severity,
                    f.action,
                    outcome,
                    f.exception,
                    int(f.occurrences),
                    f.line,
                    f.value_hash,
                    now,
                    now,
                )
                for f in findings
            ],
        )
    backend.commit()


def clear_findings(state: Any, kb_id: str, artifact_ids: Iterable[str]) -> None:
    ids = list(artifact_ids)
    if not ids:
        return
    for start in range(0, len(ids), 500):
        batch = ids[start : start + 500]
        placeholders = ",".join("?" for _ in batch)
        state.backend.execute(
            f"DELETE FROM guard_findings WHERE kb_id=? AND artifact_id IN ({placeholders})",
            (kb_id, *batch),
        )
    state.backend.commit()


def record_decision(
    state: Any,
    kb_id: str,
    *,
    source_id: str,
    relative_path: str,
    sha256: str,
    decision: str,
    note: str | None,
    actor: str | None,
) -> None:
    state.execute(
        "INSERT INTO guard_decisions(kb_id, source_id, relative_path, sha256, decision, "
        "note, decided_by, decided_at) VALUES (?,?,?,?,?,?,?,?) "
        "ON CONFLICT (kb_id, source_id, relative_path) DO UPDATE SET "
        "sha256=excluded.sha256, decision=excluded.decision, note=excluded.note, "
        "decided_by=excluded.decided_by, decided_at=excluded.decided_at",
        (kb_id, source_id, relative_path, sha256, decision, note, actor, _now()),
    )


def set_status(state: Any, kb_id: str, *, source_id: str, relative_path: str, status: str) -> int:
    _rows, count = state.backend.statement(
        "UPDATE guard_findings SET status=? WHERE kb_id=? AND source_id=? AND relative_path=?",
        (status, kb_id, source_id, relative_path),
    )
    state.backend.commit()
    return int(count or 0)


#: Outcomes under which the index holds the masked text, not the original.
MASKED_OUTCOMES = ("index", "released")


def masked_artifacts(state: Any, artifact_ids: Iterable[str]) -> set[str]:
    """Which of these documents were indexed with values masked.

    Their original file still holds the values, so a reader is shown the
    indexed text instead (`services/source_browser.py`).
    """

    ids = [str(i) for i in artifact_ids if i]
    if not ids:
        return set()
    found: set[str] = set()
    try:
        for start in range(0, len(ids), 500):
            batch = ids[start : start + 500]
            placeholders = ",".join("?" for _ in batch)
            rows = state.rows(
                "SELECT DISTINCT artifact_id FROM guard_findings WHERE action='mask' "
                f"AND outcome IN ('index','released') AND artifact_id IN ({placeholders})",
                tuple(batch),
            )
            found.update(str(dict(r)["artifact_id"]) for r in rows)
    except Exception:  # noqa: BLE001 - a store without the table masks nothing
        return set()
    return found


def finding_rows(
    state: Any,
    kb_id: str,
    *,
    source_id: str | None = None,
    category: str | None = None,
    severity: str | None = None,
    status: str | None = None,
    exception: bool | None = None,
) -> list[dict[str, Any]]:
    clauses = ["kb_id=?"]
    params: list[Any] = [kb_id]
    for column, value in (
        ("source_id", source_id),
        ("category", category),
        ("severity", severity),
        ("status", status),
    ):
        if value:
            clauses.append(f"{column}=?")
            params.append(value)
    if exception is True:
        clauses.append("exception IS NOT NULL")
    elif exception is False:
        clauses.append("exception IS NULL")
    rows = state.rows(
        f"SELECT {FINDING_COLUMNS} FROM guard_findings WHERE {' AND '.join(clauses)} "
        "ORDER BY source_id, relative_path, detector",
        tuple(params),
    )
    return [dict(r) for r in rows]


def document_rows(
    state: Any, kb_id: str, source_id: str, relative_path: str
) -> list[dict[str, Any]]:
    rows = state.rows(
        f"SELECT {FINDING_COLUMNS} FROM guard_findings WHERE kb_id=? AND source_id=? "
        "AND relative_path=?",
        (kb_id, source_id, relative_path),
    )
    return [dict(r) for r in rows]


def drop_document(state: Any, kb_id: str, source_id: str, relative_path: str) -> int:
    _rows, count = state.backend.statement(
        "DELETE FROM guard_findings WHERE kb_id=? AND source_id=? AND relative_path=?",
        (kb_id, source_id, relative_path),
    )
    state.backend.execute(
        "DELETE FROM guard_decisions WHERE kb_id=? AND source_id=? AND relative_path=?",
        (kb_id, source_id, relative_path),
    )
    state.backend.commit()
    return int(count or 0)


def source_flags(state: Any, source_id: str) -> dict[str, dict[str, Any]]:
    """Each flagged document of a source: ``{path: {count, outcome, artifact_id}}``.

    Open findings only, and none kept under an exception (a business contact
    GTM keeps on purpose is not a problem to clean up). ``outcome`` is the
    worst: held or blocked before masked before flagged. Read by the quality
    view (`services/quality.py`) for the ``sensitive`` flag.
    """

    rank = {"held": 0, "blocked": 0, "indexed_unmasked": 1, "index": 2, "released": 2}
    found: dict[str, dict[str, Any]] = {}
    try:
        rows = state.rows(
            "SELECT relative_path, artifact_id, action, outcome, occurrences "
            "FROM guard_findings WHERE source_id=? AND status='open' AND exception IS NULL",
            (source_id,),
        )
    except Exception:  # noqa: BLE001 - a store without the table has no findings
        return {}
    for row in rows:
        item = dict(row)
        path = str(item["relative_path"])
        outcome = str(item["outcome"])
        if outcome in ("index", "released") and item["action"] == "allow":
            outcome = "flagged"
        entry = found.setdefault(
            path, {"count": 0, "outcome": outcome, "artifact_id": item["artifact_id"]}
        )
        entry["count"] += int(item["occurrences"] or 1)
        if rank.get(outcome, 3) < rank.get(entry["outcome"], 3):
            entry["outcome"] = outcome
    return found


def source_version(state: Any, source_id: str) -> tuple[int, str]:
    """``(open findings, latest change)`` of a source: part of a quality snapshot's key."""

    try:
        row = state.rows(
            "SELECT COUNT(*) AS n, MAX(last_seen_at) AS latest FROM guard_findings "
            "WHERE source_id=? AND status='open'",
            (source_id,),
        )[0]
    except Exception:  # noqa: BLE001
        return (0, "")
    return (int(row["n"] or 0), str(row["latest"] or ""))
