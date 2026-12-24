from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from typing import Any

from pheasant.persistence import batches
from pheasant.persistence.node_index_schema import POSTGRES_SCHEMA

logger = logging.getLogger(__name__)


BODY_BYTES = 250_000

_UNSAFE = re.compile(r"[^\w\s]", re.UNICODE)


class NodeIndex:
    def __init__(self, state: Any) -> None:
        self.state = state
        self._ready = False
        self._populated = False

    def ensure(self) -> bool:
        if self._ready:
            return True
        try:
            if "node_id" not in self.state.backend.table_columns("graph_nodes_fts"):
                with self.state.backend.schema_lock():
                    if "node_id" not in self.state.backend.table_columns("graph_nodes_fts"):
                        self.state.conn.executescript(POSTGRES_SCHEMA)
            self.state.conn.commit()
            self._ready = True
        except Exception as exc:  # pragma: no cover - a database refusing DDL
            logger.warning("graph node index unavailable (%s); using the in-memory scan", exc)
            self._ready = False
        return self._ready

    def count(self) -> int:
        if not self.ensure():
            return 0
        rows = self.state.rows("SELECT COUNT(*) AS n FROM graph_nodes_fts")
        total = int(rows[0]["n"]) if rows else 0
        self._populated = total > 0
        return total

    def populated(self) -> bool:
        if self._populated:
            return True
        if not self.ensure():
            return False
        self._populated = bool(self.state.rows("SELECT node_id FROM graph_nodes_fts LIMIT 1"))
        return self._populated

    def replace_all(self, nodes: Iterable[tuple[str, str, str]]) -> int:
        if not self.ensure():
            return 0
        return self._replace_all_postgres(nodes)

    def _replace_all_postgres(self, nodes: Iterable[tuple[str, str, str]]) -> int:
        written = 0
        with self.state.conn:
            self.state.conn.execute(
                "CREATE TEMP TABLE pheasant_graph_nodes_stage ("
                "node_id TEXT PRIMARY KEY, source_id TEXT, body TEXT) ON COMMIT DROP"
            )
            for batch in _batched(nodes, 2000):
                batches.bulk(
                    self.state.conn,
                    "pheasant_graph_nodes_stage",
                    ("node_id", "source_id", "body"),
                    [_fitted(row) for row in batch],
                )
                written += len(batch)
            self.state.conn.execute(
                "DELETE FROM graph_nodes_fts target WHERE NOT EXISTS ("
                "SELECT 1 FROM pheasant_graph_nodes_stage stage "
                "WHERE stage.node_id=target.node_id)"
            )
            self.state.conn.execute(
                "INSERT INTO graph_nodes_fts(node_id, source_id, body) "
                "SELECT node_id, source_id, body FROM pheasant_graph_nodes_stage "
                "ON CONFLICT(node_id) DO UPDATE SET "
                "source_id=excluded.source_id, body=excluded.body "
                "WHERE graph_nodes_fts.source_id IS DISTINCT FROM excluded.source_id "
                "OR graph_nodes_fts.body IS DISTINCT FROM excluded.body"
            )
        self._populated = written > 0
        return written

    def ids(self, source_id: str | None = None) -> set[str]:
        if not self.ensure():
            return set()
        if source_id is None:
            rows = self.state.rows("SELECT node_id FROM graph_nodes_fts")
        else:
            rows = self.state.rows(
                "SELECT node_id FROM graph_nodes_fts WHERE source_id=?", (source_id,)
            )
        return {str(row["node_id"]) for row in rows}

    def has_saved_graph(self, kb_id: str) -> bool:
        return bool(self.state.rows("SELECT 1 FROM graph_nodes WHERE kb_id=? LIMIT 1", (kb_id,)))

    def persisted_ids(self, kb_id: str, source_id: str) -> set[str]:
        rows = self.state.rows(
            "SELECT node_id FROM graph_nodes WHERE kb_id=? AND source_id=?", (kb_id, source_id)
        )
        return {str(row["node_id"]) for row in rows}

    def apply(self, upserts: Iterable[tuple[str, str, str]], removals: Iterable[str]) -> int:
        if not self.ensure():
            return 0
        upserts = list(upserts)
        return self._apply_postgres(upserts, removals)

    def _apply_postgres(
        self,
        upserts: list[tuple[str, str, str]],
        removals: Iterable[str],
    ) -> int:
        upsert_ids = {node_id for node_id, _source, _body in upserts}
        removed = [node_id for node_id in removals if node_id not in upsert_ids]
        if not upserts and not removed:
            return 0
        with self.state.conn:
            for batch in _batched(iter(removed), 500):
                placeholders = ",".join("?" for _ in batch)
                self.state.conn.execute(
                    f"DELETE FROM graph_nodes_fts WHERE node_id IN ({placeholders})",
                    tuple(batch),
                )
            batches.bulk(
                self.state.conn,
                "graph_nodes_fts",
                ("node_id", "source_id", "body"),
                list({row[0]: _fitted(row) for row in upserts}.values()),
                conflict="ON CONFLICT(node_id) DO UPDATE SET "
                "source_id=excluded.source_id, body=excluded.body "
                "WHERE graph_nodes_fts.source_id IS DISTINCT FROM excluded.source_id "
                "OR graph_nodes_fts.body IS DISTINCT FROM excluded.body",
            )
        if upserts:
            self._populated = True
        return len(upserts)

    def candidate_query(
        self,
        tokens: list[str],
        source_name: Any = None,
        limit: int = 2000,
    ) -> tuple[str, list[Any]] | None:
        if not self.ensure():
            return None
        expression = _tsquery_expression(tokens)
        if not expression:
            return None
        if not self.populated():
            return None
        sql = (
            "SELECT node_id FROM graph_nodes_fts, to_tsquery('simple', ?) q "
            "WHERE search_vector @@ q"
        )
        params: list[Any] = [expression]
        if isinstance(source_name, (list, tuple)):
            from pheasant.search.criteria import source_scope_sql

            scope_sql, scope_params = source_scope_sql("source_id", list(source_name), None)
            sql += scope_sql
            params.extend(scope_params)
        elif source_name:
            sql += " AND source_id = ?"
            params.append(source_name)
        sql += " LIMIT ?"
        params.append(int(limit))
        return sql, params

    def still_populated(self) -> bool:
        self._populated = False
        return self.populated()

    def candidates(
        self,
        tokens: list[str],
        source_name: Any = None,
        limit: int = 2000,
    ) -> list[str] | None:
        built = self.candidate_query(tokens, source_name, limit)
        if built is None:
            return None
        sql, params = built
        try:
            found = [str(row["node_id"]) for row in self.state.rows(sql, tuple(params))]
        except Exception as exc:
            logger.debug("node index query failed (%s); falling back to scan", exc)
            return None
        if found:
            return found
        return found if self.still_populated() else None


def _fitted(row: tuple[str, str, str]) -> tuple[str, str, str]:
    node_id, source_id, body = row
    if len(body) * 4 <= BODY_BYTES or len(encoded := body.encode()) <= BODY_BYTES:
        return row
    kept = encoded[:BODY_BYTES].decode(errors="ignore")
    return node_id, source_id, kept.rsplit(None, 1)[0]


def _batched(items: Iterable[Any], size: int) -> Iterable[list[Any]]:
    batch: list[Any] = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def _tsquery_expression(tokens: list[str]) -> str:
    terms = []
    for token in tokens:
        cleaned = _UNSAFE.sub(" ", token).strip()
        for word in cleaned.split():
            if len(word) > 1:
                terms.append(f"{word}:*")
    return " | ".join(dict.fromkeys(terms))


def reconcile(
    index: NodeIndex,
    source_id: str,
    *,
    kb_id: str,
    graph: Callable[[], Any] | None,
    saved_rows: bool,
    missing: bool = False,
) -> tuple[int, int]:
    try:
        held = index.ids(source_id)
        added: list[tuple[str, str, str]] = []
        if saved_rows:
            if not index.has_saved_graph(kb_id):
                return 0, 0
            persisted = index.persisted_ids(kb_id, source_id)
            stale = sorted(held - persisted)
            absent = sorted(persisted - held)
            if absent and graph is not None:
                added = graph().index_rows_for(absent)
        else:
            if graph is None:
                return 0, 0
            working = graph()
            stale = [node_id for node_id in held if not working.has_node(node_id)]
            if missing:
                added = [
                    row
                    for row in working.index_rows()
                    if row[1] == source_id and row[0] not in held
                ]
        if stale or added:
            index.apply(added, stale)
            logger.warning(
                "Node index repaired for %s: %d stale row(s) removed, %d missing added",
                source_id,
                len(stale),
                len(added),
            )
        return len(stale), len(added)
    except Exception:  # noqa: BLE001 - cache maintenance is never a failed sync
        logger.warning("Could not reconcile the node index for %s", source_id, exc_info=True)
        return 0, 0
