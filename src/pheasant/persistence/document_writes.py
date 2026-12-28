from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from pheasant.persistence import batches, change_events, commit_fence, document_history

ARTIFACT_COLUMNS = (
    *("id", "source_id", "type", "path", "relative_path", "mime_type", "size_bytes", "sha256"),
    *("mtime", "git_branch", "git_commit", "last_indexed_at", "status", "acl"),
)
UPDATED_COLUMNS = tuple(name for name in ARTIFACT_COLUMNS if name not in {"id", "source_id"})
ON_CONFLICT = (
    "ON CONFLICT(id) DO UPDATE SET version_from=CASE WHEN artifacts.sha256 IS DISTINCT FROM "
    "excluded.sha256 THEN excluded.last_indexed_at "
    "ELSE coalesce(artifacts.version_from, artifacts.last_indexed_at) END,"
    + ",".join(f"{name}=excluded.{name}" for name in UPDATED_COLUMNS)
)
CLEARED_TABLES = ("chunks_fts", "symbols", "artifact_terms")

Document = tuple[dict[str, Any], list[dict[str, Any]]]
Enrichment = tuple[str, str, list[dict[str, Any]], list[dict[str, Any]]]


def basename(path: str | None) -> str:
    return str(path or "").rsplit("/", 1)[-1]


def _held(store: Any, ids: list[str]) -> set[str]:
    rows = store.rows(
        "SELECT id FROM artifacts WHERE id = ANY(?::text[]) "
        "UNION SELECT artifact_id FROM chunks WHERE artifact_id = ANY(?::text[])",
        (ids, ids),
    )
    return {str(row["id"]) for row in rows}


def _clear(store: Any, tables: Sequence[str], ids: list[str]) -> None:
    for table in tables:
        store.conn.execute(f"DELETE FROM {table} WHERE artifact_id = ANY(?::text[])", (ids,))


def replace_chunks(
    store: Any,
    documents: Sequence[Document],
    *,
    fresh: bool = False,
    on_batch: batches.OnBatch | None = None,
) -> None:
    if not documents:
        return
    ids = [str(artifact["id"]) for artifact, _chunks in documents]
    with store.conn:
        commit_fence.check(store)
        artifacts = [artifact for artifact, _chunks in documents]
        before = change_events.held(store, artifacts, fresh=fresh)
        kept: dict[str, str] = {}
        if not fresh:
            held = _held(store, ids)
            for artifact, chunks in documents:
                if artifact["id"] in held:
                    kept.update(document_history.replace_chunks(store, artifact, chunks))
        batches.bulk(
            store.conn,
            "artifacts",
            (*ARTIFACT_COLUMNS, "version_from"),
            [
                (*(artifact.get(name) for name in ARTIFACT_COLUMNS), artifact["last_indexed_at"])
                for artifact, _chunks in documents
            ],
            types={"size_bytes": "bigint"},
            conflict=ON_CONFLICT,
        )
        if not fresh:
            _clear(store, CLEARED_TABLES, ids)
        batches.bulk(
            store.conn,
            "chunks",
            (*batches.CHUNK_COLUMNS, "version_from"),
            [
                (
                    *(chunk.get(column) for column in batches.CHUNK_COLUMNS),
                    kept.get(str(chunk["id"])),
                )
                for _artifact, chunks in documents
                for chunk in chunks
            ],
            types=dict.fromkeys(batches.CHUNK_INTEGERS, "bigint"),
            on_batch=on_batch,
        )
        by_source: dict[str, list[tuple[Any, ...]]] = {}
        for artifact, chunks in documents:
            path = artifact["relative_path"] or artifact["path"]
            title = basename(path)
            by_source.setdefault(artifact["source_id"], []).extend(
                (
                    chunk["id"],
                    chunk["source_id"],
                    chunk["artifact_id"],
                    title,
                    path,
                    chunk.get("heading_path") or "",
                    chunk["text"],
                )
                for chunk in chunks
            )
        for source_id, rows in by_source.items():
            batches.bulk(
                store.conn,
                "chunks_fts",
                ("chunk_id", "source_id", "artifact_id", "title", "path", "heading_path", "text"),
                rows,
                constants={
                    "workspace_id": ("pheasant_workspace_of_source(?)", (source_id,)),
                    "kb_id": ("pheasant_kb_of_source(?)", (source_id,)),
                },
                on_batch=on_batch,
            )
        change_events.indexed(store, artifacts, before)


def _term_rows(artifact_id: str, source_id: str, terms: list[dict[str, Any]]) -> list[tuple]:
    seen: set[tuple[str, str, str]] = set()
    rows: list[tuple] = []
    for index, term in enumerate(terms):
        key = (term["node_id"], term["node_type"], term["normalized_term"])
        if key in seen:
            continue
        seen.add(key)
        rows.append(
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
    return rows


def replace_enrichment(store: Any, documents: Sequence[Enrichment]) -> None:
    if not documents:
        return
    ids = [document[0] for document in documents]
    with store.conn:
        _clear(store, ("symbols", "artifact_terms"), ids)
        batches.bulk(
            store.conn,
            "artifact_terms",
            batches.TERM_COLUMNS,
            [row for a, s, terms, _symbols in documents for row in _term_rows(a, s, terms)],
            types={"weight": "double precision"},
        )
        batches.bulk(
            store.conn,
            "symbols",
            batches.SYMBOL_COLUMNS,
            [
                tuple(symbol.get(column) for column in batches.SYMBOL_COLUMNS)
                for _a, _s, _terms, symbols in documents
                for symbol in symbols
            ],
            types={"start_line": "bigint", "end_line": "bigint"},
        )
