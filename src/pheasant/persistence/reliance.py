from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

SCHEMA = """
-- Who relies on which document (`persistence/reliance.py`): one row per user and document.
CREATE TABLE IF NOT EXISTS reliance (
  kb_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  user_id TEXT NOT NULL,
  artifact_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  relative_path TEXT NOT NULL,
  principal TEXT,
  title TEXT,
  seen_sha TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (kb_id, kind, user_id, artifact_id)
);
CREATE INDEX IF NOT EXISTS idx_reliance_document ON reliance(artifact_id);
CREATE INDEX IF NOT EXISTS idx_reliance_user ON reliance(user_id);
"""
REQUIRED_COLUMNS = {"reliance": "seen_sha"}
DRAFT, WATCH, ANSWER, FINDING, BRIEF = "draft", "watch", "answer", "finding", "brief"
WIKI = "wiki"
SAVED = {"draft": DRAFT, "question": WATCH, "wiki": WIKI}
MARKER = "reliance_filled_v1"


def now() -> str:
    return datetime.now(UTC).isoformat()


def pages_of(citations: Any) -> list[tuple[str, str]]:
    found = []
    for cite in citations or ():
        if not isinstance(cite, Mapping):
            continue
        source = cite.get("source_id") or cite.get("source")
        path = cite.get("relative_path") or cite.get("path")
        if source and path:
            found.append((str(source), str(path)))
    return list(dict.fromkeys(found))


def record(
    store: Any,
    kb_id: str,
    kind: str,
    user_id: str,
    pages: Sequence[tuple[str, str]],
    *,
    principal: str | None = None,
    title: str | None = None,
) -> None:
    with store.conn:
        store.conn.execute(
            "DELETE FROM reliance WHERE kb_id=? AND kind=? AND user_id=?", (kb_id, kind, user_id)
        )
        if not pages:
            return
        store.conn.execute(
            "INSERT INTO reliance(kb_id, kind, user_id, artifact_id, source_id, relative_path, "
            "principal, title, seen_sha, updated_at) "
            "SELECT ?, ?, ?, a.id, a.source_id, a.relative_path, ?, ?, a.sha256, ? "
            "FROM unnest(?::text[], ?::text[]) AS p(source, path) "
            "JOIN artifacts a ON a.source_id=p.source AND a.relative_path=p.path "
            "ON CONFLICT DO NOTHING",
            (
                kb_id,
                kind,
                user_id,
                principal,
                (title or "")[:300] or None,
                now(),
                [source for source, _path in pages],
                [path for _source, path in pages],
            ),
        )


def of_saved(
    store: Any,
    kb_id: str,
    artifact_id: str,
    kind: str,
    owner: str | None,
    title: str | None,
    payload: Mapping[str, Any],
) -> None:
    record(
        store,
        kb_id,
        SAVED.get(kind, ANSWER),
        artifact_id,
        pages_of(payload.get("citations")),
        principal=owner,
        title=title,
    )


def forget(store: Any, user_ids: Iterable[str]) -> None:
    store.conn.execute(
        "DELETE FROM reliance WHERE user_id = ANY(?::text[])", (sorted(set(user_ids)),)
    )


def of_documents(store: Any, artifact_ids: Sequence[str]) -> list[dict[str, Any]]:
    if not artifact_ids:
        return []
    rows = store.rows(
        "SELECT r.*, a.sha256 AS current_sha FROM reliance r "
        "LEFT JOIN artifacts a ON a.id=r.artifact_id WHERE r.artifact_id = ANY(?::text[]) "
        "ORDER BY r.updated_at DESC, r.user_id",
        (sorted(set(artifact_ids)),),
    )
    return [dict(row) for row in rows]


def fill(store: Any, *, batch: int = 200) -> int:
    import json

    if store.rows("SELECT 1 AS x FROM pheasant_schema_meta WHERE key=?", (MARKER,)):
        return 0
    last, done = "", 0
    while True:
        rows = store.rows(
            "SELECT id, kb_id, kind, owner, title, payload_json FROM saved_artifacts "
            "WHERE id > ? ORDER BY id LIMIT ?",
            (last, batch),
        )
        if not rows:
            break
        for row in rows:
            last = str(row["id"])
            with store.conn:
                held = store.rows(
                    "SELECT payload_json FROM saved_artifacts WHERE id=? FOR SHARE", (last,)
                )
                if held:
                    of_saved(
                        store,
                        str(row["kb_id"]),
                        last,
                        str(row["kind"]),
                        row["owner"],
                        row["title"],
                        json.loads(held[0]["payload_json"] or "{}"),
                    )
            done += 1
    with store.conn:
        store.conn.execute(
            "INSERT INTO pheasant_schema_meta(key, value, updated_at) VALUES(?,'1',?) "
            "ON CONFLICT(key) DO NOTHING",
            (MARKER, now()),
        )
    return done
