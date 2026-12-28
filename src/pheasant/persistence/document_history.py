from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterable
from typing import Any

from pheasant.persistence import change_events, commit_fence, time_travel

logger = logging.getLogger(__name__)

UNVERSIONED_TYPE = "memory_record"
CHANGED = "changed"
REMOVED = "removed"
EXA_SNAPSHOT = "exa_snapshot"
STARTED_MARKER = "document_history_v1"
VIEWS_REVISION = "1"
PURGE_BATCH = 500

SCHEMA = """
-- Every version of a document that is no longer the current one
-- (`persistence/document_history.py`). A version held from `valid_from` up to
-- but not including `valid_to`; the current version is the `artifacts` row.
CREATE TABLE IF NOT EXISTS document_versions (
  artifact_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  type TEXT NOT NULL,
  path TEXT NOT NULL,
  relative_path TEXT,
  mime_type TEXT,
  size_bytes BIGINT,
  sha256 TEXT,
  mtime TEXT,
  git_branch TEXT,
  git_commit TEXT,
  last_indexed_at TEXT,
  status TEXT,
  acl TEXT,
  valid_from TEXT NOT NULL,
  valid_to TEXT NOT NULL,
  reason TEXT NOT NULL,
  staged BIGINT NOT NULL DEFAULT 0,
  PRIMARY KEY (artifact_id, valid_from)
);
CREATE INDEX IF NOT EXISTS idx_document_versions_source
  ON document_versions(source_id, relative_path);
CREATE INDEX IF NOT EXISTS idx_document_versions_staged
  ON document_versions(source_id) WHERE staged = 1;
CREATE INDEX IF NOT EXISTS idx_document_versions_ended ON document_versions(valid_to);
-- The text those versions held that the current one does not. A chunk an edit
-- left alone stays in `chunks` with its own `version_from`.
CREATE TABLE IF NOT EXISTS chunk_versions (
  id TEXT NOT NULL,
  artifact_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  chunk_index INTEGER NOT NULL,
  heading_path TEXT,
  start_line INTEGER,
  end_line INTEGER,
  text TEXT NOT NULL,
  text_hash TEXT NOT NULL,
  summary TEXT,
  token_estimate INTEGER,
  page_start INTEGER,
  page_end INTEGER,
  title TEXT,
  path TEXT,
  search_vector tsvector,
  valid_from TEXT NOT NULL,
  valid_to TEXT NOT NULL,
  staged BIGINT NOT NULL DEFAULT 0,
  PRIMARY KEY (id, valid_from)
);
CREATE INDEX IF NOT EXISTS idx_chunk_versions_artifact ON chunk_versions(artifact_id);
CREATE INDEX IF NOT EXISTS idx_chunk_versions_staged
  ON chunk_versions(source_id) WHERE staged = 1;
CREATE INDEX IF NOT EXISTS idx_chunk_versions_ended ON chunk_versions(valid_to);
CREATE INDEX IF NOT EXISTS idx_chunk_versions_vector ON chunk_versions USING GIN (search_vector);
"""

REQUIRED_COLUMNS: dict[str, str | tuple[str, ...]] = {
    "document_versions": "staged",
    "chunk_versions": "staged",
    "artifacts": ("acl", "version_from"),
    "chunks": ("page_end", "private_owner", "version_from"),
}

_VERSION_COLUMNS = (
    "source_id, type, path, relative_path, mime_type, size_bytes, sha256, mtime, git_branch, "
    "git_commit, last_indexed_at, status, acl"
)
_CHUNK_COLUMNS = (
    "id, artifact_id, source_id, chunk_index, heading_path, start_line, end_line, text, "
    "text_hash, summary, token_estimate, page_start, page_end"
)
_SINCE = "coalesce({a}.version_from, {a}.last_indexed_at, '')"


def _clean(column: str) -> str:
    return f"regexp_replace(coalesce({column}, ''), '[^a-zA-Z0-9]+', ' ', 'g')"


def _vector(prefix: str = "") -> str:
    return " || ".join(
        f"setweight(to_tsvector('simple', {_clean(prefix + column)}), '{weight}')"
        for column, weight in (("title", "A"), ("path", "B"), ("heading_path", "C"), ("text", "D"))
    )


def _place(alias: str) -> str:
    return (
        f"{alias}.id || E'\\x1f' || coalesce({alias}.start_line::text, '') || E'\\x1f' || "
        f"coalesce({alias}.end_line::text, '') || E'\\x1f' || "
        f"coalesce({alias}.page_start::text, '') || E'\\x1f' || "
        f"coalesce({alias}.page_end::text, '') || E'\\x1f' || coalesce({alias}.heading_path, '')"
    )


def _place_of(chunk: dict[str, Any]) -> str:
    return "\x1f".join(
        "" if value is None else str(value)
        for value in (
            chunk["id"],
            chunk.get("start_line"),
            chunk.get("end_line"),
            chunk.get("page_start"),
            chunk.get("page_end"),
            chunk.get("heading_path"),
        )
    )


def migrate_columns(store: Any) -> None:
    for table in ("artifacts", "chunks"):
        existing = store.backend.table_columns(table)
        if existing and "version_from" not in existing:
            store.conn.execute(f"ALTER TABLE {table} ADD COLUMN version_from TEXT")


def migrate(store: Any) -> None:
    started = store.rows("SELECT value FROM pheasant_schema_meta WHERE key=?", (STARTED_MARKER,))
    if not started:
        _record(store, STARTED_MARKER, time_travel.now())
        _compress(store)
    _views(store)


def _record(store: Any, key: str, value: str) -> None:
    store.conn.execute(
        "INSERT INTO pheasant_schema_meta(key, value, updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, value, time_travel.now()),
    )
    store.conn.commit()


def _compress(store: Any) -> None:
    if store.rows(
        "SELECT 1 FROM pg_settings WHERE name = 'default_toast_compression' "
        "AND 'lz4' = ANY(enumvals)"
    ):
        store.conn.execute("ALTER TABLE chunk_versions ALTER COLUMN text SET COMPRESSION lz4")
        store.conn.commit()


TABLES = (
    "artifacts",
    "chunks",
    "chunks_fts",
    "symbols",
    "artifact_terms",
    "document_versions",
    "chunk_versions",
)


def _layouts(store: Any) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {table: [] for table in TABLES}
    for row in store.rows(
        "SELECT t.name AS relation, a.attname AS name, "
        "format_type(a.atttypid, a.atttypmod) AS type FROM unnest(?::text[]) AS t(name) "
        "JOIN pg_attribute a ON a.attrelid = to_regclass('public.' || t.name) "
        "WHERE a.attnum > 0 AND NOT a.attisdropped ORDER BY t.name, a.attnum",
        (list(TABLES),),
    ):
        out[str(row["relation"])].append((str(row["name"]), str(row["type"])))
    return out


def _views(store: Any) -> None:
    layouts = _layouts(store)
    tables = [
        int(row["id"] or 0)
        for row in store.rows(
            "SELECT to_regclass('public.' || t.name)::oid::bigint AS id "
            "FROM unnest(?::text[]) WITH ORDINALITY AS t(name, at) ORDER BY t.at",
            (list(TABLES),),
        )
    ]
    digest = hashlib.sha256(repr((VIEWS_REVISION, layouts, tables)).encode("utf-8")).hexdigest()
    held = store.rows("SELECT value FROM pheasant_schema_meta WHERE key=?", ("as_of_views",))
    if held and str(held[0]["value"]) == digest and _present(store):
        _grant(store)
        return
    schema = time_travel.SCHEMA_NAME
    conn = store.conn
    conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    conn.execute(f"CREATE SCHEMA {schema}")
    for name, body in _definitions(layouts).items():
        conn.execute(f"CREATE VIEW {schema}.{name} WITH (security_invoker = true) AS {body}")
    conn.commit()
    _grant(store)
    _record(store, "as_of_views", digest)


def _present(store: Any) -> bool:
    row = store.rows(
        "SELECT to_regclass(?) IS NOT NULL AS ok", (f"{time_travel.SCHEMA_NAME}.artifacts",)
    )
    return bool(row and row[0]["ok"])


def _grant(store: Any) -> None:
    from pheasant.persistence.workspace_scope import APP_ROLE

    schema = time_travel.SCHEMA_NAME
    if not store.rows("SELECT 1 FROM pg_roles WHERE rolname = ?", (APP_ROLE,)):
        return
    allowed = store.rows(
        "SELECT has_schema_privilege(?, ?, 'USAGE') AND has_table_privilege(?, ?, 'SELECT') AS ok",
        (APP_ROLE, schema, APP_ROLE, f"{schema}.artifacts"),
    )
    if allowed and allowed[0]["ok"]:
        return
    store.conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO {APP_ROLE}")
    store.conn.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {APP_ROLE}")
    store.conn.commit()


def _columns(
    layout: list[tuple[str, str]], alias: str, held: set[str], given: dict[str, str]
) -> str:
    out = []
    for name, kind in layout:
        if name in given:
            out.append(f"({given[name]})::{kind} AS {name}")
        elif name in held:
            out.append(f"{alias}.{name}::{kind} AS {name}")
        else:
            out.append(f"NULL::{kind} AS {name}")
    return ", ".join(out)


def _definitions(layouts: dict[str, list[tuple[str, str]]]) -> dict[str, str]:
    at = f"current_setting('{time_travel.SETTING}', true)"
    versions = {name for name, _ in layouts["document_versions"]}
    passages = {name for name, _ in layouts["chunk_versions"]}
    everything = {t: {name for name, _ in layout} for t, layout in layouts.items()}
    begun = f"(a.type = '{UNVERSIONED_TYPE}' OR {_SINCE.format(a='a')} <= {at})"
    ended = f"valid_from <= {at} AND {{v}}.valid_to > {at}"
    acl = (
        "CASE WHEN EXISTS (SELECT 1 FROM public.artifacts n WHERE n.id = v.artifact_id) "
        "THEN (SELECT n.acl FROM public.artifacts n WHERE n.id = v.artifact_id) "
        "ELSE (SELECT n.acl FROM public.document_versions n WHERE n.artifact_id = v.artifact_id "
        "ORDER BY n.valid_to DESC LIMIT 1) END"
    )
    chunk_since = f"coalesce(c.version_from, {_SINCE.format(a='a')})"
    chunk_begun = f"(a.type = '{UNVERSIONED_TYPE}' OR {chunk_since} <= {at})"
    out = {
        "artifacts": (
            f"SELECT {_columns(layouts['artifacts'], 'a', everything['artifacts'], {})} "
            f"FROM public.artifacts a WHERE {begun} UNION ALL "
            "SELECT "
            + _columns(
                layouts["artifacts"],
                "v",
                versions,
                {"id": "v.artifact_id", "acl": acl, "version_from": "v.valid_from"},
            )
            + f" FROM public.document_versions v WHERE v.{ended.format(v='v')} "
            "AND NOT EXISTS (SELECT 1 FROM public.archived_documents h "
            "WHERE h.source_id = v.source_id AND h.relative_path = v.relative_path)"
        ),
        "chunks": (
            f"SELECT {_columns(layouts['chunks'], 'c', everything['chunks'], {})} "
            "FROM public.chunks c JOIN public.artifacts a ON a.id = c.artifact_id "
            f"WHERE {chunk_begun} UNION ALL SELECT "
            + _columns(layouts["chunks"], "v", passages, {"version_from": "v.valid_from"})
            + f" FROM public.chunk_versions v WHERE v.{ended.format(v='v')}"
        ),
        "chunks_fts": (
            f"SELECT {_columns(layouts['chunks_fts'], 'f', everything['chunks_fts'], {})} "
            "FROM public.chunks_fts f JOIN public.chunks c ON c.id = f.chunk_id "
            "JOIN public.artifacts a ON a.id = f.artifact_id "
            f"WHERE {chunk_begun} UNION ALL SELECT "
            + _columns(layouts["chunks_fts"], "v", passages, {"chunk_id": "v.id"})
            + f" FROM public.chunk_versions v WHERE v.{ended.format(v='v')}"
        ),
    }
    for table in ("symbols", "artifact_terms"):
        out[table] = (
            f"SELECT {_columns(layouts[table], 'x', everything[table], {})} "
            f"FROM public.{table} x JOIN public.artifacts a ON a.id = x.artifact_id WHERE {begun}"
        )
    return out


def replace_chunks(
    store: Any, artifact: dict[str, Any], chunks: list[dict[str, Any]]
) -> dict[str, str]:
    now = str(artifact.get("last_indexed_at") or time_travel.now())
    keep = store.keep_history and artifact.get("type") != UNVERSIONED_TYPE
    places = [_place_of(chunk) for chunk in chunks]
    rows = store.conn.execute(
        "WITH prior AS (SELECT a.*, "
        f"{_SINCE.format(a='a')} AS since, a.sha256 IS DISTINCT FROM ? AS edited "
        "FROM artifacts a WHERE a.id=?), "
        "gone AS (DELETE FROM chunks WHERE artifact_id=? RETURNING *), "
        "closing AS (SELECT g.*, p.relative_path AS doc_path, p.path AS doc_origin, "
        "coalesce(g.version_from, p.since) AS since, "
        "CASE WHEN p.edited THEN ? ELSE p.since END AS until, "
        f"({_place('g')}) = ANY(?::text[]) AS kept FROM gone g CROSS JOIN prior p), "
        f"version AS (INSERT INTO document_versions(artifact_id, {_VERSION_COLUMNS}, valid_from, "
        f"valid_to, reason) SELECT p.id, {_VERSION_COLUMNS}, p.since, ?, '{CHANGED}' "
        "FROM prior p WHERE p.edited AND p.since < ? AND ?::boolean "
        "ON CONFLICT DO NOTHING), "
        f"passage AS (INSERT INTO chunk_versions({_CHUNK_COLUMNS}, title, path, search_vector, "
        f"valid_from, valid_to) SELECT {_CHUNK_COLUMNS}, title, path, {_vector()}, since, until "
        "FROM (SELECT c.*, coalesce(c.doc_path, c.doc_origin) AS path, "
        "regexp_replace(coalesce(c.doc_path, c.doc_origin), '^.*/', '') AS title "
        "FROM closing c) c WHERE NOT kept AND since < until AND ?::boolean "
        "ON CONFLICT DO NOTHING) "
        "SELECT id, since FROM closing WHERE kept",
        (artifact["sha256"], artifact["id"], artifact["id"], now, places, now, now, keep, keep),
    )
    return {str(row["id"]): str(row["since"]) for row in rows}


def _capture(store: Any, where: str, params: tuple, *, reason: str, staged: bool) -> None:
    now = time_travel.now()
    flag = 1 if staged else 0
    vector = "NULL::tsvector" if staged else _vector()
    versioned = f"a.type <> '{UNVERSIONED_TYPE}'"
    since = _SINCE.format(a="a")
    store.conn.execute(
        f"INSERT INTO chunk_versions({_CHUNK_COLUMNS}, title, path, search_vector, valid_from, "
        f"valid_to, staged) SELECT {_CHUNK_COLUMNS}, title, path, {vector}, since, ?, {flag} "
        "FROM (SELECT c.*, coalesce(a.relative_path, a.path) AS path, "
        "regexp_replace(coalesce(a.relative_path, a.path), '^.*/', '') AS title, "
        f"coalesce(c.version_from, {since}) AS since FROM chunks c "
        f"JOIN artifacts a ON a.id=c.artifact_id WHERE {versioned} AND {where}) c "
        "WHERE since < ? ON CONFLICT DO NOTHING",
        (now, *params, now),
    )
    store.conn.execute(
        f"INSERT INTO document_versions(artifact_id, {_VERSION_COLUMNS}, valid_from, valid_to, "
        f"reason, staged) SELECT a.id, {_VERSION_COLUMNS}, {since}, ?, ?, {flag} "
        f"FROM artifacts a WHERE {versioned} AND {since} < ? AND {where} ON CONFLICT DO NOTHING",
        (now, reason, now, *params),
    )


def capture_removed(store: Any, artifact_ids: list[str]) -> None:
    if not store.keep_history:
        return
    clause, params = store.dialect.in_clause("a.id", artifact_ids)
    _capture(store, clause, tuple(params), reason=REMOVED, staged=False)


def stage_source(store: Any, source_id: str) -> None:
    if not store.keep_history:
        return
    if has_staged(store, source_id):
        _settle(store, source_id)
    _capture(store, "a.source_id=?", (source_id,), reason=REMOVED, staged=True)


def has_staged(store: Any, source_id: str) -> bool:
    return bool(
        store.rows(
            "SELECT 1 AS x FROM document_versions WHERE source_id=? AND staged=1 LIMIT 1",
            (source_id,),
        )
    )


def settle(store: Any, source_id: str) -> bool:
    if not has_staged(store, source_id):
        return False
    with store.conn:
        commit_fence.check(store)
        _settle(store, source_id)
    return True


def _settle(store: Any, source_id: str) -> None:
    execute = store.conn.execute
    params = (source_id,)
    execute(
        "UPDATE artifacts a SET version_from = v.valid_from FROM document_versions v "
        "WHERE v.source_id=? AND v.staged=1 AND v.artifact_id=a.id "
        "AND v.sha256 IS NOT DISTINCT FROM a.sha256",
        params,
    )
    execute(
        "UPDATE document_versions v SET valid_to = a.version_from, "
        f"reason = '{CHANGED}' FROM artifacts a WHERE v.source_id=? AND v.staged=1 "
        "AND a.id = v.artifact_id AND v.sha256 IS DISTINCT FROM a.sha256 "
        "AND a.version_from IS NOT NULL",
        params,
    )
    execute(
        "UPDATE chunks c SET version_from = h.valid_from FROM chunk_versions h, artifacts a "
        "WHERE h.source_id=? AND h.staged=1 AND c.id = h.id AND a.id = c.artifact_id "
        f"AND ({_place('h')}) = ({_place('c')}) AND h.valid_from < {_SINCE.format(a='a')}",
        params,
    )
    execute(
        "DELETE FROM chunk_versions h USING chunks c WHERE h.source_id=? AND h.staged=1 "
        f"AND c.id = h.id AND ({_place('h')}) = ({_place('c')})",
        params,
    )
    execute(
        "UPDATE chunk_versions h SET valid_to = a.version_from FROM artifacts a "
        "WHERE h.source_id=? AND h.staged=1 AND a.id = h.artifact_id "
        "AND a.version_from IS NOT NULL",
        params,
    )
    execute(
        "DELETE FROM chunk_versions WHERE source_id=? AND staged=1 AND valid_from >= valid_to",
        params,
    )
    execute(
        "DELETE FROM document_versions v USING artifacts a WHERE v.source_id=? AND v.staged=1 "
        "AND a.id = v.artifact_id AND v.sha256 IS NOT DISTINCT FROM a.sha256",
        params,
    )
    change_events.removed_by_full_sync(store, source_id)
    execute(
        f"UPDATE chunk_versions SET staged=0, search_vector = {_vector()} "
        "WHERE source_id=? AND staged=1",
        params,
    )
    execute("UPDATE document_versions SET staged=0 WHERE source_id=? AND staged=1", params)


def purge_artifacts(store: Any, artifact_ids: Iterable[str]) -> int:
    ids = [str(i) for i in artifact_ids if i]
    count = 0
    for start in range(0, len(ids), PURGE_BATCH):
        clause, params = store.dialect.in_clause("artifact_id", ids[start : start + PURGE_BATCH])
        store.conn.execute(f"DELETE FROM chunk_versions WHERE {clause}", params)
        done = store.conn.execute(f"DELETE FROM document_versions WHERE {clause}", params)
        count += int(done.rowcount or 0)
    return count


def purge_paths(store: Any, source_id: str, relative_paths: Iterable[str]) -> int:
    paths = [str(p) for p in relative_paths if p]
    if not paths:
        return 0
    held = store.rows(
        "SELECT DISTINCT artifact_id FROM document_versions "
        "WHERE source_id=? AND relative_path = ANY(?::text[])",
        (source_id, paths),
    )
    if not held:
        return 0
    with store.conn:
        return purge_artifacts(store, [str(row["artifact_id"]) for row in held])


def purge_source(store: Any, source_id: str) -> None:
    store.conn.execute("DELETE FROM chunk_versions WHERE source_id=?", (source_id,))
    store.conn.execute("DELETE FROM document_versions WHERE source_id=?", (source_id,))


def prune(store: Any, before: str) -> int:
    with store.conn:
        store.conn.execute("DELETE FROM chunk_versions WHERE valid_to < ? AND staged=0", (before,))
        done = store.conn.execute(
            "DELETE FROM document_versions WHERE valid_to < ? AND staged=0", (before,)
        )
        return int(done.rowcount or 0)


def started_at(store: Any) -> str | None:
    rows = store.rows("SELECT value FROM pheasant_schema_meta WHERE key=?", (STARTED_MARKER,))
    return str(rows[0]["value"]) if rows else None


def versions_of(store: Any, artifact_id: str) -> list[dict[str, Any]]:
    with time_travel.latest():
        rows = store.rows(
            "SELECT artifact_id, source_id, relative_path, path, sha256, size_bytes, mime_type, "
            "git_commit, mtime, valid_from, valid_to, reason, staged FROM document_versions "
            "WHERE artifact_id=? ORDER BY valid_from DESC",
            (artifact_id,),
        )
    return [dict(row) for row in rows]


def add_version(store: Any, version: dict[str, Any], chunks: list[dict[str, Any]]) -> bool:
    title = str(version["relative_path"] or version["path"]).rsplit("/", 1)[-1]
    path = version["relative_path"] or version["path"]
    with store.conn:
        done = store.conn.execute(
            f"INSERT INTO document_versions(artifact_id, {_VERSION_COLUMNS}, valid_from, "
            "valid_to, reason) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            (
                version["artifact_id"],
                *(version.get(name.strip()) for name in _VERSION_COLUMNS.split(",")),
                version["valid_from"],
                version["valid_to"],
                version["reason"],
            ),
        )
        if not done.rowcount:
            return False
        names = [name.strip() for name in _CHUNK_COLUMNS.split(",")]
        store.conn.executemany(
            f"INSERT INTO chunk_versions({_CHUNK_COLUMNS}, title, path, valid_from, valid_to) "
            f"VALUES({','.join('?' for _ in names)},?,?,?,?) ON CONFLICT DO NOTHING",
            [
                (
                    *(chunk.get(name) for name in names),
                    title,
                    path,
                    version["valid_from"],
                    version["valid_to"],
                )
                for chunk in chunks
            ],
        )
        store.conn.execute(
            f"UPDATE chunk_versions SET search_vector = {_vector()} "
            "WHERE artifact_id=? AND valid_from=? AND search_vector IS NULL",
            (version["artifact_id"], version["valid_from"]),
        )
    return True


def texts(
    store: Any, source_id: str, artifact_ids: list[str] | None, after: tuple[str, str], limit: int
) -> list[dict[str, Any]]:
    clause, params = "", ()
    if artifact_ids is not None:
        condition, params = store.dialect.in_clause("artifact_id", artifact_ids)
        clause = f" AND {condition}"
    return [
        dict(row)
        for row in store.rows(
            "SELECT id, valid_from, artifact_id, text, start_line FROM chunk_versions "
            f"WHERE source_id=? AND (id, valid_from) > (?, ?){clause} "
            "ORDER BY id, valid_from LIMIT ?",
            (source_id, *after, *params, limit),
        )
    ]


def usage(store: Any) -> dict[str, dict[str, int]]:
    return {
        str(row["source_id"]): {"versions": int(row["n"]), "bytes": int(row["bytes"] or 0)}
        for row in store.rows(
            "SELECT v.source_id, COUNT(*) AS n, (SELECT SUM(octet_length(c.text)) "
            "FROM chunk_versions c WHERE c.source_id = v.source_id) AS bytes "
            "FROM document_versions v GROUP BY v.source_id"
        )
    }


def rewrite(store: Any, passages: list[tuple[str, str, str]]) -> None:
    with store.conn:
        store.conn.executemany(
            "UPDATE chunk_versions SET text=?, summary=?, search_vector=NULL "
            "WHERE id=? AND valid_from=?",
            [(text, text[:240], chunk_id, since) for chunk_id, since, text in passages],
        )
        store.conn.execute(
            f"UPDATE chunk_versions SET search_vector = {_vector()} "
            "WHERE search_vector IS NULL AND staged=0 AND id = ANY(?::text[])",
            ([chunk_id for chunk_id, _since, _text in passages],),
        )
