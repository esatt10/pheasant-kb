from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from pheasant.persistence import media_tables
from pheasant.persistence.media_tables import after, now

SCHEMA = """
-- One row for each online video or sound file someone added (`services/media_links.py`).
CREATE TABLE IF NOT EXISTS media_links (
  source_id TEXT NOT NULL,
  url TEXT NOT NULL,
  kind TEXT NOT NULL,
  site TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  channel TEXT NOT NULL DEFAULT '',
  duration_ms BIGINT,
  captions TEXT,
  words_by TEXT,
  etag TEXT,
  size_bytes BIGINT,
  added_by TEXT,
  added_at TEXT NOT NULL,
  refreshed_at TEXT,
  next_check_at TEXT,
  problem TEXT,
  private_ok BIGINT,
  PRIMARY KEY (source_id, url)
);
-- What a person wrote about a moment of an online video.
CREATE TABLE IF NOT EXISTS media_link_notes (
  id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  url TEXT NOT NULL,
  at_ms BIGINT NOT NULL,
  text TEXT NOT NULL,
  noted_by TEXT,
  noted_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_media_link_notes ON media_link_notes(source_id, url, at_ms);
-- The videos an indexed web page shows (`web/page_videos.py`).
CREATE TABLE IF NOT EXISTS page_videos (
  artifact_id TEXT NOT NULL,
  url TEXT NOT NULL,
  source_id TEXT NOT NULL,
  page_url TEXT NOT NULL,
  page_title TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  duration_ms BIGINT,
  captions TEXT NOT NULL DEFAULT '',
  how TEXT NOT NULL,
  state TEXT NOT NULL,
  found_at TEXT NOT NULL,
  size_bytes BIGINT,
  PRIMARY KEY (artifact_id, url)
);
CREATE INDEX IF NOT EXISTS idx_page_videos_source ON page_videos(source_id, state);
CREATE INDEX IF NOT EXISTS idx_page_videos_url ON page_videos(url);
CREATE TABLE IF NOT EXISTS page_videos_looked (
  artifact_id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  looked_at TEXT NOT NULL
);
"""

REQUIRED_COLUMNS = {
    "media_links": "private_ok",
    "media_link_notes": "noted_at",
    "page_videos": "size_bytes",
    "page_videos_looked": "looked_at",
}
MEDIA_SCHEMA = media_tables.SCHEMA + SCHEMA
MEDIA_COLUMNS = {**media_tables.REQUIRED_COLUMNS, **REQUIRED_COLUMNS}
FOUND, DISMISSED, ADDED, UNREACHED = "found", "dismissed", "added", "unreached"
TABLES = tuple(REQUIRED_COLUMNS)


def links(state: Any, source_id: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            "SELECT * FROM media_links WHERE source_id=? ORDER BY added_at, url", (source_id,)
        )
    ]


def link(state: Any, source_id: str, url: str) -> dict[str, Any] | None:
    rows = state.rows("SELECT * FROM media_links WHERE source_id=? AND url=?", (source_id, url))
    return dict(rows[0]) if rows else None


def add(state: Any, source_id: str, row: dict[str, Any], actor: str | None) -> bool:
    values = {**row, "source_id": source_id, "added_by": actor, "added_at": now()}
    names = list(values)
    return bool(
        state.execute_returning(
            f"INSERT INTO media_links({', '.join(names)}) VALUES({', '.join('?' for _ in names)}) "
            "ON CONFLICT(source_id, url) DO NOTHING RETURNING url",
            tuple(values.values()),
        )
    )


def change(store: Any, source: str, address: str, /, **values: Any) -> None:
    store.execute(
        f"UPDATE media_links SET {', '.join(f'{name}=?' for name in values)} "
        "WHERE source_id=? AND url=?",
        (*values.values(), source, address),
    )


def remove(state: Any, source_id: str, urls: Sequence[str]) -> None:
    for table in ("media_links", "media_link_notes"):
        state.execute(
            f"DELETE FROM {table} WHERE source_id=? AND url = ANY(?::text[])",
            (source_id, list(urls)),
        )


def due(state: Any, limit: int = 20) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            "SELECT * FROM media_links WHERE kind <> 'file' AND next_check_at IS NOT NULL "
            "AND next_check_at <= ? ORDER BY next_check_at LIMIT ?",
            (now(), limit),
        )
    ]


def notes(state: Any, source_id: str, url: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            "SELECT id, at_ms, text, noted_by, noted_at FROM media_link_notes "
            "WHERE source_id=? AND url=? ORDER BY at_ms, noted_at",
            (source_id, url),
        )
    ]


def note(state: Any, source_id: str, url: str, at_ms: int, text: str, actor: str | None) -> str:
    made = uuid.uuid4().hex
    state.execute(
        "INSERT INTO media_link_notes(id, source_id, url, at_ms, text, noted_by, noted_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (made, source_id, url, int(at_ms), text, actor, now()),
    )
    return made


def drop_note(state: Any, source_id: str, url: str, note_id: str) -> bool:
    return bool(
        state.execute_returning(
            "DELETE FROM media_link_notes WHERE id=? AND source_id=? AND url=? RETURNING id",
            (note_id, source_id, url),
        )
    )


def looked(state: Any, source_id: str) -> dict[str, str]:
    return {
        str(row["artifact_id"]): str(row["sha256"])
        for row in state.rows(
            "SELECT artifact_id, sha256 FROM page_videos_looked WHERE source_id=?", (source_id,)
        )
    }


def saw(
    state: Any, source_id: str, artifact_id: str, sha256: str, rows: Sequence[dict[str, Any]]
) -> None:
    stamp = now()
    held = [str(row["url"]) for row in rows]
    state.execute(
        "DELETE FROM page_videos WHERE artifact_id=? AND NOT (url = ANY(?::text[]))",
        (artifact_id, held),
    )
    for row in rows:
        state.execute(
            "INSERT INTO page_videos(artifact_id, url, source_id, page_url, page_title, title, "
            "duration_ms, captions, how, state, found_at) VALUES(?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(artifact_id, url) DO UPDATE SET page_title=excluded.page_title, "
            "title=excluded.title, duration_ms=excluded.duration_ms, captions=excluded.captions",
            (
                artifact_id,
                row["url"],
                source_id,
                row["page_url"],
                row.get("page_title") or "",
                row.get("title") or "",
                row.get("duration_ms"),
                row.get("captions") or "",
                row["how"],
                row.get("state") or FOUND,
                stamp,
            ),
        )
    state.execute(
        "INSERT INTO page_videos_looked(artifact_id, source_id, sha256, looked_at) "
        "VALUES(?,?,?,?) ON CONFLICT(artifact_id) DO UPDATE SET sha256=excluded.sha256, "
        "looked_at=excluded.looked_at",
        (artifact_id, source_id, sha256, stamp),
    )


def on_pages(state: Any, *, sources: Sequence[str], states: Sequence[str]) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            "SELECT v.* FROM page_videos v JOIN artifacts a ON a.id=v.artifact_id "
            "WHERE v.source_id = ANY(?::text[]) AND v.state = ANY(?::text[]) "
            "ORDER BY v.found_at DESC, v.page_url, v.url LIMIT 1000",
            (list(sources), list(states)),
        )
    ]


def unsized(state: Any, limit: int = 5) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            "SELECT url, MIN(page_url) AS page_url FROM page_videos WHERE state=? "
            "AND how <> 'player' AND duration_ms IS NULL AND size_bytes IS NULL "
            "GROUP BY url ORDER BY url LIMIT ?",
            (FOUND, limit),
        )
    ]


def sized(state: Any, url: str, size: int) -> None:
    state.execute(
        "UPDATE page_videos SET size_bytes=? WHERE url=? AND size_bytes IS NULL", (size, url)
    )


def of_page(state: Any, artifact_id: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            "SELECT * FROM page_videos WHERE artifact_id=? ORDER BY url", (artifact_id,)
        )
    ]


def pages_with(state: Any, url: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            "SELECT v.artifact_id, v.source_id, v.page_url, v.page_title, a.relative_path "
            "FROM page_videos v JOIN artifacts a ON a.id=v.artifact_id WHERE v.url=? "
            "ORDER BY v.found_at LIMIT 50",
            (url,),
        )
    ]


def set_found(state: Any, sources: Sequence[str], urls: Sequence[str], to: str) -> int:
    return len(
        state.execute_returning(
            "UPDATE page_videos SET state=? WHERE source_id = ANY(?::text[]) "
            "AND url = ANY(?::text[]) RETURNING url",
            (to, list(sources), list(urls)),
        )
    )


def forget_gone(state: Any, source_id: str) -> None:
    for table in ("page_videos", "page_videos_looked"):
        state.execute(
            f"DELETE FROM {table} WHERE source_id=? AND NOT EXISTS "
            f"(SELECT 1 FROM artifacts a WHERE a.id={table}.artifact_id)",
            (source_id,),
        )


def lost_sources(state: Any) -> None:
    for table in TABLES:
        state.execute(
            f"DELETE FROM {table} WHERE NOT EXISTS "
            f"(SELECT 1 FROM sources s WHERE s.id={table}.source_id)"
        )


def check_again(days: float) -> str:
    return after(days * 86_400)
