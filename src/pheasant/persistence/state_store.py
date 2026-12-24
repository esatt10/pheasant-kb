from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import batches, commit_fence, document_history, retired_tables
from pheasant.persistence.answer_tables import REQUIRED_COLUMNS as ANSWER_REQUIRED_COLUMNS
from pheasant.persistence.backends import PostgresBackend, StateBackend, open_backend
from pheasant.persistence.derived_indexes import migrate_derived_indexes
from pheasant.persistence.document_timings import REQUIRED_COLUMNS as TIMING_REQUIRED_COLUMNS
from pheasant.persistence.exa_calls import REQUIRED_COLUMNS as EXA_REQUIRED_COLUMNS
from pheasant.persistence.gap_store import REQUIRED_COLUMNS as GAP_REQUIRED_COLUMNS
from pheasant.persistence.guard_tables import REQUIRED_COLUMNS as GUARD_REQUIRED_COLUMNS
from pheasant.persistence.lexical_index import (
    bm25_repeat_counts,
    migrate_lexical_index,
    validate_lexical_index,
)
from pheasant.persistence.live_schema import REQUIRED_COLUMNS as LIVE_REQUIRED_COLUMNS
from pheasant.persistence.pack_tables import REQUIRED_COLUMNS as PACK_REQUIRED_COLUMNS
from pheasant.persistence.schema import schema_for
from pheasant.persistence.secrets import resolve_dsn
from pheasant.persistence.served_tables import REQUIRED_COLUMNS as SERVED_REQUIRED_COLUMNS
from pheasant.persistence.team_schema import REQUIRED_COLUMNS as TEAM_REQUIRED_COLUMNS

logger = logging.getLogger(__name__)

_FOLD_COLUMNS = (
    "SELECT record_id, COALESCE(NULLIF(tier, ''), 'hot') AS tier, subsumed_by, valid_until "
    "FROM memory_records"
)


def _basename(path: str | None) -> str:
    text = str(path or "")
    return text.rsplit("/", 1)[-1] if "/" in text else text


SCHEMA_VERSION = "8"


class StateStore:
    def __init__(
        self,
        *,
        backend: StateBackend | None = None,
        lexical_index: str | None = None,
        lexical_weights: tuple[float, ...] = (8.0, 3.0, 2.0, 1.0),
        keep_tsvector_index: bool = True,
        keep_history: bool = True,
    ):
        self.keep_history = keep_history
        if backend is None:
            backend = PostgresBackend(resolve_dsn(None))
        self.backend = backend
        if lexical_index is not None:
            lexical_index = validate_lexical_index(lexical_index, backend.dialect)
        self.lexical_index = lexical_index
        self.keep_tsvector_index = bool(keep_tsvector_index)
        self.bm25_counts = (
            bm25_repeat_counts(tuple(lexical_weights)) if lexical_index == "pg_textsearch" else None
        )

    @classmethod
    def from_config(cls, config: Any) -> StateStore:
        storage = getattr(config, "storage", None)
        backend_name = str(getattr(storage, "backend", "postgres") or "postgres").lower()
        if backend_name != "postgres":
            raise ValueError(
                f"storage.backend is {backend_name!r}; the state store is PostgreSQL "
                "(SQLite was removed in 2.0). Set storage.backend: postgres, or delete the key."
            )
        lexical_index = str(getattr(storage, "lexical_index", "") or "pg_textsearch")
        from pheasant.persistence import workspace_scope

        workspace_scope.configure(
            str(getattr(config, "knowledge_base_id", "") or ""),
            enforced=bool(getattr(storage, "row_security", False)),
        )
        from pheasant.search.ranking import RankingParameters

        base = RankingParameters.from_config(config)
        weights = (base.title_weight, base.path_weight, base.heading_weight, base.text_weight)
        return cls(
            backend=open_backend(
                resolve_dsn(storage),
                pool_size=int(getattr(storage, "pool_size", 10) or 10),
            ),
            lexical_index=lexical_index,
            lexical_weights=weights,
            keep_tsvector_index=bool(getattr(storage, "keep_tsvector_index", True)),
            keep_history=bool(getattr(getattr(storage, "history", None), "enabled", True)),
        )

    @property
    def dialect(self):
        return self.backend.dialect

    @property
    def conn(self):
        return self.backend.conn

    def migrate(self) -> None:
        from pheasant.persistence import workspace_scope

        with workspace_scope.system():
            self._migrate_postgres()

    _EVALUATION_RUN_COLUMNS: tuple[tuple[str, str], ...] = (
        ("phase", "TEXT"),
        ("phase_detail", "TEXT"),
        ("completed_units", "INTEGER NOT NULL DEFAULT 0"),
        ("total_units", "INTEGER NOT NULL DEFAULT 0"),
        ("heartbeat_at", "TEXT"),
        ("owner", "TEXT"),
        ("attempts", "INTEGER NOT NULL DEFAULT 0"),
        ("error", "TEXT"),
    )

    _TUNING_EXPERIMENT_COLUMNS: tuple[tuple[str, str], ...] = (
        ("cancel_requested", "INTEGER NOT NULL DEFAULT 0"),
        ("cancel_requested_by", "TEXT"),
    )

    _SAVED_ARTIFACT_COLUMNS = (
        ("session_id", "TEXT"),
        ("channel", "TEXT"),
        ("archived_at", "TEXT"),
        ("publication_state", "TEXT NOT NULL DEFAULT 'published'"),
    )

    def _migrate_chunk_pages(self) -> None:
        columns = self.backend.table_columns("chunks")
        for column in ("page_start", "page_end"):
            if columns and column not in columns:
                self.conn.execute(f"ALTER TABLE chunks ADD COLUMN {column} INTEGER")

    def _migrate_saved_artifacts(self) -> None:
        from pheasant.persistence.artifact_migrations import migrate_saved_artifacts

        migrate_saved_artifacts(self)

    def _migrate_tuning_control(self) -> None:
        existing = self.backend.table_columns("tuning_experiments")
        if not existing:
            return
        for column, declaration in self._TUNING_EXPERIMENT_COLUMNS:
            if column not in existing:
                self.conn.execute(
                    f"ALTER TABLE tuning_experiments ADD COLUMN {column} {declaration}"
                )

    def _migrate_evaluation_progress(self) -> None:
        existing = self.backend.table_columns("evaluation_runs")
        if not existing:
            return
        for column, declaration in self._EVALUATION_RUN_COLUMNS:
            if column not in existing:
                self.conn.execute(f"ALTER TABLE evaluation_runs ADD COLUMN {column} {declaration}")
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_evaluation_runs_live "
            "ON evaluation_runs(kb_id, status, heartbeat_at)"
        )

    def _migrate_postgres(self) -> None:
        from pheasant.persistence.extension_migrations import migrate_extensions

        with self.backend.schema_lock():
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS pheasant_schema_meta ("
                "key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            self.conn.commit()
            version = self.rows("SELECT value FROM pheasant_schema_meta WHERE key=?", ("core",))
            required: dict[str, str | tuple[str, ...]] = {
                "artifact_outbox": "revision",
                "artifacts": "acl",
                "index_tasks": "id",
                "source_leases": "source_id",
                "sync_fingerprints": "scope",
                "log_tasks": "id",
                "interaction_events": "answer_text",
                "memory_candidates": "id",
                "evaluation_runs": "heartbeat_at",
                "evaluation_replays": "id",
                "evaluation_requests": "last_error",
                "archived_documents": "acl",
                "sync_runs": "cancel_reason",
                "sync_requests": "cancel_reason",
                "auth_tokens": "last_used_at",
                "oauth_clients": "data_json",
                "answer_streams": "updated_at",
                "saved_artifacts": "publication_state",
                "durable_jobs": "dismissed_at",
                "artifact_source_migrations": "original_config_json",
                "artifact_versions": "payload_json",
                "artifact_publications": "revision_id",
                "region_settings": "updated_by",
                "connections": "check_json",
                "access_grants": "updated_at",
                "usage_daily": "b9",
                "artifact_watchers": "pause_reason",
                "watch_changes": "trigger",
                "watch_notices": "read_at",
                "change_cursors": "position_id",
                "source_guides": "guide_json",
                "chunks": ("page_end", "private_owner"),
                "person_defaults": "default_kb",
                "private_scopes": "owner_principal",
                **GAP_REQUIRED_COLUMNS,
                **LIVE_REQUIRED_COLUMNS,
                **TIMING_REQUIRED_COLUMNS,
                **commit_fence.REQUIRED_COLUMNS,
                **ANSWER_REQUIRED_COLUMNS,
                **GUARD_REQUIRED_COLUMNS,
                **PACK_REQUIRED_COLUMNS,
                **SERVED_REQUIRED_COLUMNS,
                **TEAM_REQUIRED_COLUMNS,
                **EXA_REQUIRED_COLUMNS,
                **document_history.REQUIRED_COLUMNS,
                "knowledge_base_lifecycle": "updated_by",
            }
            schema_present = all(
                set((column,) if isinstance(column, str) else column)
                <= set(self.backend.table_columns(table))
                for table, column in required.items()
            )
            if version and str(version[0]["value"]) == SCHEMA_VERSION and schema_present:
                migrate_derived_indexes(self)
                migrate_lexical_index(self)
                migrate_extensions(self)
                return
            self.backend.executescript(schema_for(self.backend.dialect))
            if "acl" not in self.backend.table_columns("artifacts"):
                self.conn.execute("ALTER TABLE artifacts ADD COLUMN acl TEXT")
            interaction_columns = self.backend.table_columns("interaction_events")
            if interaction_columns and "answer_text" not in interaction_columns:
                self.conn.execute("ALTER TABLE interaction_events ADD COLUMN answer_text TEXT")
            if interaction_columns and "result_paths_json" not in interaction_columns:
                self.conn.execute(
                    "ALTER TABLE interaction_events ADD COLUMN result_paths_json TEXT"
                )
            self._migrate_evaluation_progress()
            self._migrate_tuning_control()
            self._migrate_saved_artifacts()
            self._migrate_chunk_pages()
            document_history.migrate_columns(self)
            commit_fence.migrate(self)
            migrate_derived_indexes(self)
            migrate_lexical_index(self)
            self.conn.execute(
                "INSERT INTO pheasant_schema_meta(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                "updated_at=excluded.updated_at",
                ("core", SCHEMA_VERSION, datetime.now(UTC).isoformat()),
            )
            self.conn.commit()
            migrate_extensions(self)

    def get_fingerprint(self, scope: str) -> str | None:
        rows = self.rows("SELECT fingerprint FROM sync_fingerprints WHERE scope=?", (scope,))
        return str(rows[0]["fingerprint"]) if rows else None

    def set_fingerprint(self, scope: str, fingerprint: str, updated_at: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO sync_fingerprints (scope, fingerprint, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(scope) DO UPDATE SET fingerprint=excluded.fingerprint, "
                "updated_at=excluded.updated_at",
                (scope, fingerprint, updated_at),
            )

    def clear_fingerprint(self, scope: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM sync_fingerprints WHERE scope=?", (scope,))

    def replace_idp_groups(self, mapping: dict[str, list[str]], synced_at: str) -> bool:
        desired = {(principal, group) for principal, groups in mapping.items() for group in groups}
        current = {
            (row[0], row[1]) for row in self.rows("SELECT principal, group_name FROM idp_groups")
        }
        changed = desired != current
        with self.conn:
            if changed:
                self.conn.execute("DELETE FROM idp_groups")
                self.conn.executemany(
                    "INSERT INTO idp_groups(principal, group_name) VALUES(?,?)",
                    sorted(desired),
                )
            self.conn.execute(
                """INSERT INTO idp_sync_meta(key, value) VALUES('synced_at', ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                (synced_at,),
            )
        self.idp_generation = getattr(self, "idp_generation", 0) + 1
        return changed

    def idp_groups_for(self, principals: set[str]) -> set[str]:
        if not principals:
            return set()
        ordered = sorted(principals)
        placeholders = ",".join("?" for _ in ordered)
        rows = self.rows(
            f"SELECT group_name FROM idp_groups WHERE principal IN ({placeholders})",
            tuple(ordered),
        )
        return {row[0] for row in rows}

    def idp_synced_at(self) -> str | None:
        rows = self.rows("SELECT value FROM idp_sync_meta WHERE key='synced_at'")
        return str(rows[0]["value"]) if rows else None

    def idp_principal_count(self) -> int:
        rows = self.rows("SELECT COUNT(DISTINCT principal) AS c FROM idp_groups")
        return int(rows[0]["c"]) if rows else 0

    def artifact_acls(self, artifact_ids: list[str]) -> dict[str, str | None]:
        if not artifact_ids:
            return {}
        placeholders = ",".join("?" for _ in artifact_ids)
        rows = self.rows(
            f"SELECT id, acl FROM artifacts WHERE id IN ({placeholders})",
            tuple(artifact_ids),
        )
        return {row[0]: row[1] for row in rows}

    def upsert_knowledge_base(
        self,
        kb_id: str,
        name: str,
        description: str | None,
        cfg_hash: str,
        now: str,
    ) -> None:
        self.conn.execute(
            """INSERT INTO knowledge_bases(
                id,name,description,config_hash,created_at,updated_at
            )
            VALUES(?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                name=excluded.name,
                description=excluded.description,
                config_hash=excluded.config_hash,
                updated_at=excluded.updated_at""",
            (kb_id, name, description, cfg_hash, now, now),
        )
        self.conn.commit()

    def upsert_source(
        self,
        source_id: str,
        kb_id: str,
        name: str,
        source_type: str,
        path: str,
        enabled: bool,
        config: dict[str, Any],
        status: str = "registered",
        *,
        clear_removal: bool = True,
    ) -> None:
        if clear_removal:
            self.conn.execute("DELETE FROM removed_sources WHERE source_id=?", (source_id,))
        self.conn.execute(
            """INSERT INTO sources(
                id,knowledge_base_id,name,type,path,enabled,config_json,last_status
            )
            VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                name=excluded.name,
                type=excluded.type,
                path=excluded.path,
                enabled=excluded.enabled,
                config_json=excluded.config_json,
                last_status=COALESCE(sources.last_status, excluded.last_status)""",
            (
                source_id,
                kb_id,
                name,
                source_type,
                path,
                int(enabled),
                json.dumps(config, default=str),
                status,
            ),
        )
        self.conn.commit()

    def source_removed(self, source_id: str) -> bool:
        return bool(self.rows("SELECT 1 FROM removed_sources WHERE source_id=?", (source_id,)))

    def mark_source_removed(self, source_id: str) -> None:
        self.conn.execute(
            "INSERT INTO removed_sources(source_id, removed_at) VALUES(?,?) "
            "ON CONFLICT(source_id) DO UPDATE SET removed_at=excluded.removed_at",
            (source_id, datetime.now(UTC).isoformat()),
        )
        self.conn.commit()

    def replace_artifact_chunks(
        self,
        artifact: dict[str, Any],
        chunks: list[dict[str, Any]],
        *,
        fresh: bool = False,
        on_batch: batches.OnBatch | None = None,
    ) -> None:
        with self.conn:
            commit_fence.check(self)
            kept = {} if fresh else document_history.replace_chunks(self, artifact, chunks)
            self.conn.execute(
                """INSERT INTO artifacts(
                    id,source_id,type,path,relative_path,mime_type,size_bytes,
                    sha256,mtime,git_branch,git_commit,last_indexed_at,status,acl,version_from
                )
                VALUES(
                    :id,:source_id,:type,:path,:relative_path,:mime_type,:size_bytes,
                    :sha256,:mtime,:git_branch,:git_commit,:last_indexed_at,:status,:acl,
                    :last_indexed_at
                )
                ON CONFLICT(id) DO UPDATE SET
                    version_from=CASE WHEN artifacts.sha256 IS DISTINCT FROM excluded.sha256
                        THEN excluded.last_indexed_at
                        ELSE coalesce(artifacts.version_from, artifacts.last_indexed_at) END,
                    type=excluded.type,
                    path=excluded.path,
                    relative_path=excluded.relative_path,
                    mime_type=excluded.mime_type,
                    size_bytes=excluded.size_bytes,
                    sha256=excluded.sha256,
                    mtime=excluded.mtime,
                    git_branch=excluded.git_branch,
                    git_commit=excluded.git_commit,
                    last_indexed_at=excluded.last_indexed_at,
                    status=excluded.status,
                    acl=excluded.acl""",
                {"acl": None, **artifact},
            )
            if not fresh:
                self.conn.execute("DELETE FROM chunks_fts WHERE artifact_id=?", (artifact["id"],))
                self.conn.execute("DELETE FROM symbols WHERE artifact_id=?", (artifact["id"],))
                self.conn.execute(
                    "DELETE FROM artifact_terms WHERE artifact_id=?", (artifact["id"],)
                )
            if not chunks:
                return
            title = _basename(artifact["relative_path"] or artifact["path"])
            path = artifact["relative_path"] or artifact["path"]
            batches.insert(
                self.conn,
                """INSERT INTO chunks(
                    id,artifact_id,source_id,chunk_index,heading_path,start_line,
                    end_line,text,text_hash,summary,token_estimate,page_start,page_end,version_from
                )
                VALUES(
                    :id,:artifact_id,:source_id,:chunk_index,:heading_path,
                    :start_line,:end_line,:text,:text_hash,:summary,:token_estimate,
                    :page_start,:page_end,:version_from
                )""",
                [
                    {
                        "page_start": None,
                        "page_end": None,
                        **chunk,
                        "version_from": kept.get(str(chunk["id"])),
                    }
                    for chunk in chunks
                ],
                on_batch,
            )
            batches.insert(
                self.conn,
                """INSERT INTO chunks_fts(
                    chunk_id,source_id,artifact_id,title,path,heading_path,text,
                    workspace_id,kb_id
                )
                VALUES(?,?,?,?,?,?,?,pheasant_workspace_of_source(?),pheasant_kb_of_source(?))""",
                [
                    (
                        chunk["id"],
                        chunk["source_id"],
                        chunk["artifact_id"],
                        title,
                        path,
                        chunk.get("heading_path") or "",
                        chunk["text"],
                        chunk["source_id"],
                        chunk["source_id"],
                    )
                    for chunk in chunks
                ],
                on_batch,
            )

    def replace_artifact_enrichment(
        self,
        artifact_id: str,
        source_id: str,
        terms: list[dict[str, Any]],
        symbols: list[dict[str, Any]],
    ) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM symbols WHERE artifact_id=?", (artifact_id,))
            self.conn.execute("DELETE FROM artifact_terms WHERE artifact_id=?", (artifact_id,))
            seen_terms: set[tuple[str, str, str]] = set()
            term_rows: list[tuple[Any, ...]] = []
            for index, term in enumerate(terms):
                key = (
                    term["node_id"],
                    term["node_type"],
                    term["normalized_term"],
                )
                if key in seen_terms:
                    continue
                seen_terms.add(key)
                term_rows.append(
                    (
                        f"{artifact_id}:term:{index:04d}",
                        artifact_id,
                        source_id,
                        term["node_id"],
                        term["node_type"],
                        term["term"],
                        term["normalized_term"],
                        float(term.get("weight") or 1.0),
                        json.dumps(term.get("metadata") or {}, default=str),
                    )
                )
            if term_rows:
                self.conn.executemany(
                    """INSERT INTO artifact_terms(
                        id,artifact_id,source_id,node_id,node_type,term,
                        normalized_term,weight,metadata_json
                    )
                    VALUES(?,?,?,?,?,?,?,?,?)""",
                    term_rows,
                )
            if symbols:
                self.conn.executemany(
                    """INSERT INTO symbols(
                        id,artifact_id,source_id,language,symbol_type,name,
                        qualified_name,start_line,end_line,signature,docstring_summary
                    )
                    VALUES(
                        :id,:artifact_id,:source_id,:language,:symbol_type,:name,
                        :qualified_name,:start_line,:end_line,:signature,:docstring_summary
                    )""",
                    list(symbols),
                )

    def mark_source_indexed(self, source_id: str, now: str, status: str = "healthy") -> None:
        self.conn.execute(
            "UPDATE sources SET last_indexed_at=?, last_status=? WHERE id=?",
            (now, status, source_id),
        )
        self.conn.commit()

    def mark_source_status(self, source_id: str, status: str) -> None:
        self.conn.execute(
            "UPDATE sources SET last_status=? WHERE id=?",
            (status, source_id),
        )
        self.conn.commit()

    def set_source_enabled(self, source_id: str, enabled: bool, status: str | None = None) -> None:
        if status is None:
            self.conn.execute(
                "UPDATE sources SET enabled=? WHERE id=?",
                (int(enabled), source_id),
            )
        else:
            self.conn.execute(
                "UPDATE sources SET enabled=?, last_status=? WHERE id=?",
                (int(enabled), status, source_id),
            )
        self.conn.commit()

    def get_source(self, source_id: str) -> dict[str, Any] | None:
        rows = self.rows(
            "SELECT * FROM sources WHERE id=? OR name=? LIMIT 1",
            (source_id, source_id),
        )
        return dict(rows[0]) if rows else None

    def get_source_checkpoint(self, source_id: str) -> dict[str, Any] | None:
        rows = self.rows(
            """SELECT source_id, connector_type, cursor_json, high_watermark_json,
                      updated_at, status
               FROM source_checkpoints WHERE source_id=?""",
            (source_id,),
        )
        if not rows:
            return None
        row = rows[0]
        return {
            "source_id": row["source_id"],
            "connector_type": row["connector_type"],
            "cursor": json.loads(row["cursor_json"] or "{}"),
            "high_watermark": json.loads(row["high_watermark_json"] or "{}"),
            "updated_at": row["updated_at"],
            "status": row["status"],
        }

    def set_source_checkpoint(
        self,
        source_id: str,
        connector_type: str,
        cursor: dict[str, Any],
        high_watermark: dict[str, Any],
        updated_at: str,
        status: str = "healthy",
    ) -> None:
        self.conn.execute(
            """INSERT INTO source_checkpoints(
                source_id,connector_type,cursor_json,high_watermark_json,updated_at,status
            )
            VALUES(?,?,?,?,?,?)
            ON CONFLICT(source_id) DO UPDATE SET
                connector_type=excluded.connector_type,
                cursor_json=excluded.cursor_json,
                high_watermark_json=excluded.high_watermark_json,
                updated_at=excluded.updated_at,
                status=excluded.status""",
            (
                source_id,
                connector_type,
                json.dumps(cursor, default=str, sort_keys=True),
                json.dumps(high_watermark, default=str, sort_keys=True),
                updated_at,
                status,
            ),
        )
        self.conn.commit()

    def list_source_checkpoints(self) -> list[dict[str, Any]]:
        rows = self.rows(
            """SELECT source_id, connector_type, cursor_json, high_watermark_json,
                      updated_at, status
               FROM source_checkpoints ORDER BY source_id"""
        )
        return [
            {
                "source_id": row["source_id"],
                "connector_type": row["connector_type"],
                "cursor": json.loads(row["cursor_json"] or "{}"),
                "high_watermark": json.loads(row["high_watermark_json"] or "{}"),
                "updated_at": row["updated_at"],
                "status": row["status"],
            }
            for row in rows
        ]

    def replace_memory_records(self, source_id: str, records: list[dict[str, Any]]) -> int:
        with self.conn:
            earned = {
                str(row["record_id"]): row
                for row in self.conn.execute(
                    "SELECT record_id, salience, uses, last_used_at, "
                    "observations, last_seen, variants, tier, subsumed_by "
                    "FROM memory_records WHERE source_id=?",
                    (source_id,),
                )
            }
            self.conn.execute("DELETE FROM memory_records WHERE source_id=?", (source_id,))
            for record in records:
                prior = earned.get(str(record.get("record_id")))
                self.conn.execute(
                    """INSERT INTO memory_records(
                        record_id,artifact_id,source_id,scope,subject,kind,asserted_at,
                        valid_from,valid_until,supersedes,tags,written_by,canon_key,
                        salience,uses,last_used_at,observations,last_seen,variants,
                        tier,subsumed_by,schema_version
                    )
                    VALUES(
                        :record_id,:artifact_id,:source_id,:scope,:subject,:kind,:asserted_at,
                        :valid_from,:valid_until,:supersedes,:tags,:written_by,:canon_key,
                        :salience,:uses,:last_used_at,:observations,:last_seen,:variants,
                        :tier,:subsumed_by,:schema_version
                    )""",
                    {
                        "subject": None,
                        "kind": "fact",
                        "valid_from": None,
                        "valid_until": None,
                        "supersedes": None,
                        "tags": None,
                        "written_by": None,
                        "canon_key": None,
                        "schema_version": 1,
                        **record,
                        "salience": float(prior["salience"]) if prior else 1.0,
                        "uses": int(prior["uses"]) if prior else 0,
                        "last_used_at": prior["last_used_at"] if prior else None,
                        "observations": int(prior["observations"]) if prior else 0,
                        "last_seen": prior["last_seen"] if prior else None,
                        "variants": prior["variants"] if prior else None,
                        "tier": str(prior["tier"]) if prior and prior["tier"] else "hot",
                        "subsumed_by": prior["subsumed_by"] if prior else None,
                    },
                )
        return len(records)

    def record_memory_use(self, record_ids: list[str], when: str) -> int:
        if not record_ids:
            return 0
        placeholders = ",".join("?" for _ in record_ids)
        try:
            with self.conn:
                cursor = self.conn.execute(
                    "UPDATE memory_records SET uses = uses + 1, last_used_at = ? "
                    f"WHERE record_id IN ({placeholders})",
                    (when, *record_ids),
                )
            return int(cursor.rowcount or 0)
        except Exception:  # pragma: no cover - never fail a query over a counter
            logger.debug("memory use counters not recorded", exc_info=True)
            return 0

    def find_canonical_record(self, canon_digest: str, *, now: str) -> str | None:
        rows = self.rows(
            f"{_FOLD_COLUMNS} "
            "WHERE canon_key = ? AND (COALESCE(valid_until, '') = '' OR valid_until > ?) "
            "ORDER BY record_id LIMIT 1",
            (canon_digest, now),
        )
        return self._resolve_fold_target(rows, now) if rows else None

    _MAX_SUBSUMED_HOPS = 8

    def _resolve_fold_target(self, rows: list[Any], now: str) -> str | None:
        record_id = str(rows[0]["record_id"])
        if str(rows[0]["tier"]) == "hot":
            return record_id
        seen = {record_id}
        target = rows[0]["subsumed_by"]
        for _ in range(self._MAX_SUBSUMED_HOPS):
            if not target or str(target) in seen:
                return None
            seen.add(str(target))
            hop = self.rows(
                f"{_FOLD_COLUMNS} WHERE record_id = ? "
                "AND (COALESCE(valid_until, '') = '' OR valid_until > ?)",
                (str(target), now),
            )
            if not hop:
                return None
            if str(hop[0]["tier"]) == "hot":
                return str(hop[0]["record_id"])
            target = hop[0]["subsumed_by"]
        return None

    def foldable_record(self, record_id: str, *, now: str) -> str | None:
        rows = self.rows(
            f"{_FOLD_COLUMNS} WHERE record_id = ?",
            (record_id,),
        )
        if not rows:
            return record_id
        valid_until = rows[0]["valid_until"]
        if valid_until and str(valid_until) <= now:
            return None
        return self._resolve_fold_target(rows, now)

    def reinforce_memory_record(
        self, record_id: str, submitted_text: str, when: str, *, max_variants: int = 8
    ) -> None:
        try:
            with self.conn:
                row = self.conn.execute(
                    "SELECT variants FROM memory_records WHERE record_id = ?", (record_id,)
                ).fetchone()
                variants: list[str] = []
                if row is not None and row["variants"]:
                    try:
                        variants = json.loads(row["variants"])
                    except (TypeError, ValueError):
                        variants = []
                text = str(submitted_text or "").strip()
                if text and text not in variants and len(variants) < max_variants:
                    variants.append(text)
                self.conn.execute(
                    "UPDATE memory_records SET observations = observations + 1, "
                    "last_seen = ?, variants = ? WHERE record_id = ?",
                    (when, json.dumps(variants) if variants else None, record_id),
                )
        except Exception:  # pragma: no cover - never fail a write over a counter
            logger.debug("memory reinforcement not recorded", exc_info=True)

    def memory_salience_rows(self) -> list[dict[str, Any]]:
        try:
            rows = self.rows(
                "SELECT record_id, scope, subject, kind, asserted_at, uses, last_used_at, "
                "salience, observations, last_seen "
                "FROM memory_records"
            )
        except Exception:  # pragma: no cover - state store older than 33.5
            return []
        return [dict(row) for row in rows]

    def memory_scope_tier_counts(self) -> list[dict[str, Any]]:
        try:
            rows = self.rows(
                "SELECT scope, COALESCE(NULLIF(tier, ''), 'hot') AS tier, COUNT(*) AS n "
                "FROM memory_records GROUP BY scope, tier"
            )
        except Exception:  # pragma: no cover - state store older than Phase 2
            return []
        return [dict(row) for row in rows]

    def set_memory_salience(self, scores: dict[str, float]) -> None:
        if not scores:
            return
        with self.conn:
            self.conn.executemany(
                "UPDATE memory_records SET salience = ? WHERE record_id = ?",
                [(value, key) for key, value in sorted(scores.items())],
            )

    def memory_compaction_rows(self) -> list[dict[str, Any]]:
        try:
            rows = self.rows(
                "SELECT record_id, scope, subject, kind, written_by, tier, subsumed_by, "
                "observations "
                "FROM memory_records"
            )
        except Exception:  # pragma: no cover - state store older than Phase 3
            return []
        return [dict(row) for row in rows]

    def subsume_records(
        self,
        canonical_id: str,
        member_ids: list[str],
        *,
        absorbed_observations: int,
        now: str,
        rule_id: str,
        params_hash: str,
        op: str = "subsume",
    ) -> int:
        ids = [str(i) for i in member_ids if i and i != canonical_id]
        if not ids:
            return 0
        with self.conn:
            placeholders = ",".join("?" for _ in ids)
            cursor = self.conn.execute(
                f"UPDATE memory_records SET tier='cold', subsumed_by=? "
                f"WHERE record_id IN ({placeholders})",
                (canonical_id, *ids),
            )
            demoted = int(cursor.rowcount or 0)
            if absorbed_observations:
                self.conn.execute(
                    "UPDATE memory_records SET observations = observations + ? WHERE record_id = ?",
                    (absorbed_observations, canonical_id),
                )
            for member_id in ids:
                row_id = hashlib.blake2b(
                    f"{op}|{member_id}|{canonical_id}|{params_hash}".encode(),
                    digest_size=16,
                ).hexdigest()
                self.conn.execute(
                    "INSERT INTO memory_compactions"
                    "(id, op, member_id, canonical_id, rule_id, params_hash, at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (id) DO NOTHING",
                    (row_id, op, member_id, canonical_id, rule_id, params_hash, now),
                )
        return demoted

    def upsert_memory_candidate(self, candidate: dict[str, Any]) -> bool:
        rows = self.execute_returning(
            "INSERT INTO memory_candidates("
            "id, rule_id, params_hash, scope, subject, kind, text, written_by, "
            "evidence_json, observations, sessions, first_seen, last_seen, status"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "observations=excluded.observations, sessions=excluded.sessions, "
            "evidence_json=excluded.evidence_json, last_seen=excluded.last_seen "
            "WHERE memory_candidates.status='pending' "
            "RETURNING id",
            (
                str(candidate["id"]),
                str(candidate["rule_id"]),
                str(candidate["params_hash"]),
                str(candidate["scope"]),
                candidate.get("subject"),
                str(candidate.get("kind") or "fact"),
                str(candidate["text"]),
                candidate.get("written_by"),
                candidate.get("evidence_json"),
                int(candidate.get("observations") or 1),
                int(candidate.get("sessions") or 1),
                str(candidate["first_seen"]),
                str(candidate["last_seen"]),
                "pending",
            ),
        )
        return bool(rows)

    def list_memory_candidates(
        self,
        *,
        status: str | None = "pending",
        rule_id: str | None = None,
        principal: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if rule_id:
            clauses.append("rule_id = ?")
            params.append(rule_id)
        if principal is not None:
            clauses.append("(written_by IS NULL OR written_by = ?)")
            params.append(principal)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(int(limit))
        rows = self.rows(
            "SELECT id, rule_id, params_hash, scope, subject, kind, text, written_by, "
            "evidence_json, observations, sessions, first_seen, last_seen, status, "
            "admitted_by, record_id, decided_at "
            f"FROM memory_candidates{where} ORDER BY last_seen DESC, id LIMIT ?",
            tuple(params),
        )
        return [dict(row) for row in rows]

    def get_memory_candidate(self, candidate_id: str) -> dict[str, Any] | None:
        rows = self.rows(
            "SELECT id, rule_id, params_hash, scope, subject, kind, text, written_by, "
            "evidence_json, observations, sessions, first_seen, last_seen, status, "
            "admitted_by, record_id, decided_at "
            "FROM memory_candidates WHERE id = ?",
            (candidate_id,),
        )
        return dict(rows[0]) if rows else None

    def decide_memory_candidate(
        self,
        candidate_id: str,
        *,
        status: str,
        admitted_by: str,
        record_id: str | None = None,
        when: str,
    ) -> bool:
        rows = self.execute_returning(
            "UPDATE memory_candidates SET status=?, admitted_by=?, record_id=?, "
            "decided_at=? WHERE id=? AND status='pending' RETURNING id",
            (str(status), str(admitted_by), record_id, str(when), str(candidate_id)),
        )
        return bool(rows)

    def expire_memory_candidates(self, *, older_than: str) -> int:
        rows = self.execute_returning(
            "UPDATE memory_candidates SET status='expired', decided_at=? "
            "WHERE status='pending' AND last_seen < ? RETURNING id",
            (str(older_than), str(older_than)),
        )
        return len(rows)

    def memory_candidate_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in self.rows(
            "SELECT status, COUNT(*) AS c FROM memory_candidates GROUP BY status", ()
        ):
            counts[str(row["status"])] = int(row["c"])
        return counts

    def interaction_events_by_id(self, event_ids: list[str]) -> list[dict[str, Any]]:
        if not event_ids:
            return []
        placeholders = ",".join("?" for _ in event_ids)
        rows = self.rows(
            "SELECT id, trace_id, span_id, parent_span_id, modality, operation, "
            "principal, session_id, started_at, duration_ms, status, query_text, "
            "answer_text, criteria_json, result_ids_json, result_paths_json, "
            "result_count, top_score "
            f"FROM interaction_events WHERE id IN ({placeholders}) "
            "ORDER BY started_at, id",
            tuple(event_ids),
        )
        return [dict(row) for row in rows]

    def memory_compaction_ledger(
        self,
        *,
        canonical_id: str | None = None,
        member_id: str | None = None,
        params_hash: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[str] = []
        if canonical_id is not None:
            clauses.append("canonical_id = ?")
            params.append(canonical_id)
        if member_id is not None:
            clauses.append("member_id = ?")
            params.append(member_id)
        if params_hash is not None:
            clauses.append("params_hash = ?")
            params.append(params_hash)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        try:
            rows = self.rows(
                "SELECT id, op, member_id, canonical_id, rule_id, params_hash, at "
                f"FROM memory_compactions{where} ORDER BY at, id",
                tuple(params),
            )
        except Exception:  # pragma: no cover - state store older than Phase 3
            return []
        return [dict(row) for row in rows]

    def delete_source_artifacts(self, source_id: str) -> int:
        rows = self.rows("SELECT COUNT(*) AS c FROM artifacts WHERE source_id=?", (source_id,))
        count = int(rows[0]["c"]) if rows else 0
        with self.conn:
            document_history.stage_source(self, source_id)
            for table in ("chunks_fts", "chunks", "symbols", "artifact_terms", "artifacts"):
                self.conn.execute(f"DELETE FROM {table} WHERE source_id=?", (source_id,))
        return count

    def delete_artifacts(self, artifact_ids: list[str], *, keep_history: bool = False) -> int:
        ids = [str(i) for i in artifact_ids if i]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        params = tuple(ids)
        with self.conn:
            retired_tables.forget_documents(self, ids)
            if keep_history:
                document_history.capture_removed(self, ids)
            else:
                document_history.purge_artifacts(self, ids)
            self.conn.execute(
                f"DELETE FROM chunks_fts WHERE artifact_id IN ({placeholders})", params
            )
            self.conn.execute(f"DELETE FROM chunks WHERE artifact_id IN ({placeholders})", params)
            self.conn.execute(f"DELETE FROM symbols WHERE artifact_id IN ({placeholders})", params)
            self.conn.execute(
                f"DELETE FROM artifact_terms WHERE artifact_id IN ({placeholders})", params
            )
            cursor = self.conn.execute(
                f"DELETE FROM artifacts WHERE id IN ({placeholders})", params
            )
            return int(cursor.rowcount or 0)

    def delete_source_checkpoint(self, source_id: str) -> None:
        self.execute("DELETE FROM source_checkpoints WHERE source_id=?", (source_id,))

    def delete_source(self, source_id: str) -> None:
        with self.conn:
            retired_tables.forget_source(self, source_id)
            self.conn.execute(
                "INSERT INTO removed_sources(source_id, removed_at) VALUES(?,?) "
                "ON CONFLICT(source_id) DO UPDATE SET removed_at=excluded.removed_at",
                (source_id, datetime.now(UTC).isoformat()),
            )
            self.conn.execute("DELETE FROM chunks_fts WHERE source_id=?", (source_id,))
            self.conn.execute("DELETE FROM chunks WHERE source_id=?", (source_id,))
            self.conn.execute("DELETE FROM symbols WHERE source_id=?", (source_id,))
            self.conn.execute("DELETE FROM artifact_terms WHERE source_id=?", (source_id,))
            self.conn.execute("DELETE FROM memory_records WHERE source_id=?", (source_id,))
            document_history.purge_source(self, source_id)
            self.conn.execute("DELETE FROM artifacts WHERE source_id=?", (source_id,))
            self.conn.execute("DELETE FROM source_checkpoints WHERE source_id=?", (source_id,))
            self.conn.execute("DELETE FROM archived_documents WHERE source_id=?", (source_id,))
            self.conn.execute("DELETE FROM sources WHERE id=?", (source_id,))

    @staticmethod
    def new_sync_event_id() -> str:
        return f"{time.time_ns():020d}{uuid.uuid4().hex[:12]}"

    def append_sync_event(
        self,
        event_id: str,
        source_id: str | None,
        event_type: str,
        status: str,
        started_at: str | None,
        finished_at: str | None,
        details: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO sync_events(
                id,source_id,event_type,status,started_at,finished_at,details_json,error_json
            )
            VALUES(?,?,?,?,?,?,?,?)""",
            (
                event_id,
                source_id,
                event_type,
                status,
                started_at,
                finished_at,
                json.dumps(details or {}, default=str, sort_keys=True),
                json.dumps(error, default=str, sort_keys=True) if error else None,
            ),
        )
        self.conn.commit()

    def list_sync_events(
        self,
        source_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        where = ""
        params: list[Any] = []
        if source_id:
            where = "WHERE source_id=?"
            params.append(source_id)
        params.extend([limit, offset])
        rows = self.rows(
            f"""SELECT * FROM sync_events
                {where}
                ORDER BY finished_at DESC, started_at DESC, id DESC
                LIMIT ? OFFSET ?""",
            tuple(params),
        )
        events = []
        for row in rows:
            event = dict(row)
            event["details"] = json.loads(event.pop("details_json") or "{}")
            error_json = event.pop("error_json")
            event["error"] = json.loads(error_json) if error_json else None
            events.append(event)
        return events

    def append_source_audit_event(
        self,
        event_id: str,
        source_id: str | None,
        action: str,
        actor: str | None,
        transport: str | None,
        client_id: str | None,
        created_at: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO source_audit_events(
                id,source_id,action,actor,transport,client_id,created_at,details_json
            )
            VALUES(?,?,?,?,?,?,?,?)""",
            (
                event_id,
                source_id,
                action,
                actor,
                transport,
                client_id,
                created_at,
                json.dumps(details or {}, default=str, sort_keys=True),
            ),
        )
        self.conn.commit()

    def list_source_audit_events(
        self,
        source_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        where = ""
        params: list[Any] = []
        if source_id:
            where = "WHERE source_id=?"
            params.append(source_id)
        params.extend([limit, offset])
        rows = self.rows(
            f"""SELECT * FROM source_audit_events
                {where}
                ORDER BY created_at DESC, id DESC
                LIMIT ? OFFSET ?""",
            tuple(params),
        )
        events = []
        for row in rows:
            event = dict(row)
            event["details"] = json.loads(event.pop("details_json") or "{}")
            events.append(event)
        return events

    def get_manifest(self, source_name: str) -> dict[str, Any] | None:
        rows = self.rows(
            "SELECT payload_json FROM manifests WHERE source_name=?",
            (source_name,),
        )
        if not rows:
            return None
        return json.loads(rows[0]["payload_json"])

    def set_manifest(self, source_name: str, payload: dict[str, Any], updated_at: str) -> None:
        self.conn.execute(
            """INSERT INTO manifests(source_name,payload_json,updated_at)
            VALUES(?,?,?)
            ON CONFLICT(source_name) DO UPDATE SET
                payload_json=excluded.payload_json,
                updated_at=excluded.updated_at""",
            (source_name, json.dumps(payload, sort_keys=True, default=str), updated_at),
        )
        self.conn.commit()

    def manifest_exists(self, source_name: str) -> bool:
        rows = self.rows(
            "SELECT 1 FROM manifests WHERE source_name=? LIMIT 1",
            (source_name,),
        )
        return bool(rows)

    def delete_manifest(self, source_name: str) -> None:
        self.conn.execute("DELETE FROM manifests WHERE source_name=?", (source_name,))
        self.conn.commit()

    def artifact_state(self, source_id: str, artifact_id: str) -> dict[str, Any] | None:
        rows = self.rows(
            """SELECT artifacts.id, artifacts.sha256, artifacts.status,
                      COUNT(chunks.id) AS chunk_count
               FROM artifacts
               LEFT JOIN chunks ON chunks.artifact_id=artifacts.id
               WHERE artifacts.source_id=? AND artifacts.id=?
               GROUP BY artifacts.id""",
            (source_id, artifact_id),
        )
        return dict(rows[0]) if rows else None

    def rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[Any]:
        return self.backend.rows(sql, params)

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.backend.execute(sql, params)
        self.backend.commit()

    def execute_returning(self, sql: str, params: tuple[Any, ...] = ()) -> list[Any]:
        result, _rowcount = self.backend.statement(sql, params)
        self.backend.commit()
        return result

    def close(self) -> None:
        self.backend.close()
