from __future__ import annotations

import contextvars
import logging
from collections.abc import Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import batches, commit_fence, graph_candidates, link_input
from pheasant.persistence.graph_codec import (
    _ZERO_FOLD,
    BATCH,
    DIGEST_HEX,
    EDGE_KEY,
    PROMOTED_EDGE_KEYS,
    PROMOTED_NODE_KEYS,
    _batched,
    _digest,
    _endpoint_clauses,
    edge_attrs,
    edge_attrs_dict,
    edge_row,
    fold,
    node_attrs,
    node_attrs_dict,
    node_row,
)
from pheasant.persistence.graph_frontier import bounded_rows, ranked_frontier
from pheasant.persistence.pg_driver import planner_settings

__all__ = [
    "BATCH",
    "DIGEST_HEX",
    "EDGE_KEY",
    "PROMOTED_EDGE_KEYS",
    "PROMOTED_NODE_KEYS",
    "GraphRowStore",
    "edge_attrs",
    "edge_attrs_dict",
    "edge_row",
    "fold",
    "node_attrs",
    "node_attrs_dict",
    "node_row",
]

logger = logging.getLogger(__name__)

_NODE_READ = ("node_id", *PROMOTED_NODE_KEYS, "attrs")
_EDGE_READ = (*EDGE_KEY, "source_id", "attrs")
_NODE_WRITE = ("kb_id", "node_id", *PROMOTED_NODE_KEYS, "attrs", "digest")
_EDGE_WRITE = ("kb_id", *EDGE_KEY, "source_id", "attrs", "digest")


READ_AHEAD_KEYS = 32
READ_AHEAD_PAGES = 128


def read_ahead(state: Any) -> dict[str, str]:
    held = getattr(state, "_read_ahead", None)
    if held is None:
        rows = state.rows(
            "SELECT max_val AS most FROM pg_settings WHERE name = 'effective_io_concurrency'"
        )
        most = int(rows[0]["most"] or 0) if rows else 0
        held = {"enable_seqscan": "off", "enable_indexscan": "off"}
        if most:
            held["effective_io_concurrency"] = str(min(most, READ_AHEAD_PAGES))
        state._read_ahead = held
    return held


class GraphRowStore:
    def __init__(self, state: Any) -> None:
        self.state = state
        self._edge_types: dict[str, tuple[str, tuple[str, ...]]] = {}

    def apply_delta(
        self,
        kb_id: str,
        *,
        node_upserts: Iterable[tuple[str, dict[str, Any]]] = (),
        node_removals: Iterable[str] = (),
        edge_upserts: Iterable[tuple[str, str, int, dict[str, Any]]] = (),
        edge_removals: Iterable[tuple[str, str]] = (),
    ) -> dict[str, int]:
        nodes = list(node_upserts)
        removed_nodes = [node for node in node_removals]
        edges = list(edge_upserts)
        removed_edges = list(edge_removals)
        if (
            not (nodes or removed_nodes or edges or removed_edges)
            and link_input.LINK_INPUT.get() is None
        ):
            return {"nodes": 0, "edges": 0, "removed_nodes": 0, "removed_edges": 0}

        node_rows = [node_row(kb_id, node_id, attrs) for node_id, attrs in nodes]
        edge_rows = [
            edge_row(kb_id, source, target, seq, attrs) for source, target, seq, attrs in edges
        ]
        touched_nodes = [node_id for node_id, _attrs in nodes] + removed_nodes
        touched_pairs = {(source, target) for source, target, _seq, _attrs in edges}
        touched_pairs |= set(removed_edges)

        edge_out = self._write(
            kb_id, node_rows, edge_rows, touched_nodes, touched_pairs, removed_nodes
        )
        return {
            "nodes": len(node_rows),
            "edges": len(edge_rows),
            "removed_nodes": len(removed_nodes),
            "removed_edges": max(0, len(edge_out) - len(edge_rows)),
        }

    def _write(
        self,
        kb_id: str,
        node_rows: list[tuple],
        edge_rows: list[tuple],
        touched_nodes: list[str],
        touched_pairs: set[tuple[str, str]],
        removed_nodes: list[str],
    ) -> dict[Any, str]:
        with self.state.conn:
            commit_fence.check(self.state)
            self.state.rows("SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", (kb_id,))
            link_input.check(
                self.state,
                kb_id,
                nodes={row[1]: row[-1] for row in node_rows},
                removed=set(removed_nodes),
                pairs=touched_pairs,
                drawn={(row[1], row[2]) for row in edge_rows},
            )
            if not (node_rows or touched_nodes or touched_pairs or removed_nodes):
                return {}
            node_out: dict[Any, str] = {}
            edge_out: dict[Any, str] = {}
            if not self._is_empty(kb_id):
                self._delete_nodes(kb_id, touched_nodes, node_out)
                self._delete_edges(kb_id, touched_pairs, edge_out)
                self._delete_edges_touching(kb_id, removed_nodes, edge_out)
            self._insert_nodes(node_rows)
            self._insert_edges(edge_rows)
            self._fold(
                kb_id,
                node_out=list(node_out.values()),
                node_in=[row[-1] for row in node_rows],
                edge_out=list(edge_out.values()),
                edge_in=[row[-1] for row in edge_rows],
                node_change=len(node_rows) - len(node_out),
                edge_change=len(edge_rows) - len(edge_out),
            )
        return edge_out

    def _is_empty(self, kb_id: str) -> bool:
        return not self.state.rows(
            "SELECT node_id FROM graph_nodes WHERE kb_id=? LIMIT 1", (kb_id,)
        )

    def _delete_nodes(self, kb_id: str, node_ids: list[str], out: dict[Any, str]) -> None:
        for batch in _batched(node_ids):
            clause, params = self.state.dialect.in_clause("node_id", batch)
            for row in self.state.conn.execute(
                f"DELETE FROM graph_nodes WHERE kb_id=? AND {clause} RETURNING node_id, digest",
                (kb_id, *params),
            ):
                out[str(row["node_id"])] = str(row["digest"])

    def _delete_edges(self, kb_id: str, pairs: set[tuple[str, str]], out: dict[Any, str]) -> None:
        returning = ",".join(f"held.{column}" for column in (*EDGE_KEY, "digest"))
        for batch in _batched(sorted(pairs)):
            with planner_settings(enable_seqscan="off", enable_hashjoin="off"):
                rows = self.state.conn.execute(
                    "DELETE FROM graph_edges held "
                    "USING unnest(?::text[],?::text[]) AS pair(source,target) "
                    "WHERE held.kb_id=? AND held.source=pair.source AND held.target=pair.target "
                    f"RETURNING {returning}",
                    (*(list(side) for side in zip(*batch, strict=True)), kb_id),
                )
            for row in rows:
                out[tuple(row[column] for column in EDGE_KEY)] = str(row["digest"])

    def _delete_edges_touching(self, kb_id: str, node_ids: list[str], out: dict[Any, str]) -> None:
        returning = f" RETURNING {', '.join(EDGE_KEY)}, digest"
        for clause, group in _endpoint_clauses(kb_id, node_ids):
            for row in self.state.conn.execute(
                f"DELETE FROM graph_edges WHERE {clause}{returning}", tuple(group)
            ):
                out[tuple(row[column] for column in EDGE_KEY)] = str(row["digest"])

    def _insert_nodes(self, rows: list[tuple]) -> None:
        batches.bulk(self.state.conn, "graph_nodes", _NODE_WRITE, rows)

    def _insert_edges(self, rows: list[tuple]) -> None:
        batches.bulk(self.state.conn, "graph_edges", _EDGE_WRITE, rows, types={"seq": "bigint"})

    def delete_source(self, kb_id: str, source_name: str) -> dict[str, int]:
        rows = self.state.rows(
            "SELECT node_id FROM graph_nodes WHERE kb_id=? AND source_id=?",
            (kb_id, source_name),
        )
        return self.apply_delta(kb_id, node_removals=[str(row["node_id"]) for row in rows])

    def publish(self, kb_id: str) -> dict[str, Any]:
        rows = self.state.rows(
            "SELECT node_fold, edge_fold FROM graph_generations WHERE kb_id=?", (kb_id,)
        )
        node_fold = str(rows[0]["node_fold"]) if rows else _ZERO_FOLD
        edge_fold = str(rows[0]["edge_fold"]) if rows else _ZERO_FOLD
        nodes, edges = self.counts(kb_id)
        identifier = _digest(node_fold, edge_fold, str(nodes), str(edges))[:16]
        published_at = datetime.now(UTC).isoformat()
        self.state.execute(
            "INSERT INTO graph_generations"
            "(kb_id,generation_id,published_at,nodes,edges,node_fold,edge_fold)"
            " VALUES(?,?,?,?,?,?,?) ON CONFLICT(kb_id) DO UPDATE SET"
            " generation_id=excluded.generation_id, published_at=excluded.published_at,"
            " nodes=excluded.nodes, edges=excluded.edges",
            (kb_id, identifier, published_at, nodes, edges, node_fold, edge_fold),
        )
        return {
            "generation_id": identifier,
            "published_at": published_at,
            "nodes": nodes,
            "edges": edges,
        }

    def published_generation(self, kb_id: str) -> dict[str, Any] | None:
        rows = self.state.rows(
            "SELECT generation_id, published_at, nodes, edges FROM graph_generations WHERE kb_id=?",
            (kb_id,),
        )
        if not rows:
            return None
        row = rows[0]
        return {
            "generation_id": str(row["generation_id"]),
            "published_at": row["published_at"],
            "nodes": int(row["nodes"]),
            "edges": int(row["edges"]),
        }

    def _fold(
        self,
        kb_id: str,
        *,
        node_out: list[str],
        node_in: list[str],
        edge_out: list[str],
        edge_in: list[str],
        node_change: int,
        edge_change: int,
    ) -> None:
        rows = self.state.rows(
            "SELECT nodes, edges, node_fold, edge_fold FROM graph_generations WHERE kb_id=?"
            " FOR UPDATE",
            (kb_id,),
        )
        node_fold = fold(str(rows[0]["node_fold"]) if rows else _ZERO_FOLD, *node_out, *node_in)
        edge_fold = fold(str(rows[0]["edge_fold"]) if rows else _ZERO_FOLD, *edge_out, *edge_in)
        node_count = max(0, (int(rows[0]["nodes"]) if rows else 0) + node_change)
        edge_count = max(0, (int(rows[0]["edges"]) if rows else 0) + edge_change)
        if rows:
            self.state.conn.execute(
                "UPDATE graph_generations SET node_fold=?, edge_fold=?, nodes=?, edges=?"
                " WHERE kb_id=?",
                (node_fold, edge_fold, node_count, edge_count, kb_id),
            )
            return
        self.state.conn.execute(
            "INSERT INTO graph_generations"
            "(kb_id,generation_id,published_at,nodes,edges,node_fold,edge_fold)"
            " VALUES(?,?,?,?,?,?,?)",
            (
                kb_id,
                "",
                datetime.now(UTC).isoformat(),
                node_count,
                edge_count,
                node_fold,
                edge_fold,
            ),
        )

    def recompute_folds(self, kb_id: str) -> dict[str, str]:
        nodes = _ZERO_FOLD
        for row in self._stream("graph_nodes", ("node_id",), kb_id):
            nodes = fold(nodes, str(row["digest"]))
        edges = _ZERO_FOLD
        for row in self._stream("graph_edges", EDGE_KEY, kb_id):
            edges = fold(edges, str(row["digest"]))
        node_count, edge_count = self.recount(kb_id)
        self.state.execute(
            "INSERT INTO graph_generations"
            "(kb_id,generation_id,published_at,nodes,edges,node_fold,edge_fold)"
            " VALUES(?,?,?,?,?,?,?) ON CONFLICT(kb_id) DO UPDATE SET"
            " node_fold=excluded.node_fold, edge_fold=excluded.edge_fold",
            (
                kb_id,
                "",
                datetime.now(UTC).isoformat(),
                node_count,
                edge_count,
                nodes,
                edges,
            ),
        )
        return {"node_fold": nodes, "edge_fold": edges}

    def counts(self, kb_id: str) -> tuple[int, int]:
        rows = self.state.rows("SELECT nodes, edges FROM graph_generations WHERE kb_id=?", (kb_id,))
        if rows:
            return int(rows[0]["nodes"]), int(rows[0]["edges"])
        return self.recount(kb_id)

    def recount(self, kb_id: str) -> tuple[int, int]:
        nodes = self.state.rows("SELECT COUNT(*) AS n FROM graph_nodes WHERE kb_id=?", (kb_id,))
        edges = self.state.rows("SELECT COUNT(*) AS n FROM graph_edges WHERE kb_id=?", (kb_id,))
        return (int(nodes[0]["n"]) if nodes else 0, int(edges[0]["n"]) if edges else 0)

    def type_counts(self, kb_id: str) -> dict[str, int]:
        rows = self.state.rows(
            "SELECT type, COUNT(*) AS n FROM graph_nodes WHERE kb_id=? GROUP BY type",
            (kb_id,),
        )
        return {str(row["type"]): int(row["n"]) for row in rows if row["type"] is not None}

    def get_node(self, kb_id: str, node_id: str) -> dict[str, Any] | None:
        rows = self.state.rows(
            "SELECT * FROM graph_nodes WHERE kb_id=? AND node_id=?", (kb_id, node_id)
        )
        return node_attrs(rows[0]) if rows else None

    def get_nodes(
        self, kb_id: str, node_ids: Iterable[str], materialized: bool = False
    ) -> dict[str, dict[str, Any]]:
        decode = node_attrs_dict if materialized else node_attrs
        found: dict[str, dict[str, Any]] = {}
        for batch in _batched(list(node_ids)):
            if not batch:
                continue
            clause, params = self.state.dialect.in_clause("node_id", batch)
            many = len(batch) >= READ_AHEAD_KEYS
            with planner_settings(**(read_ahead(self.state) if many else {})):
                rows = self.state.rows(
                    f"SELECT * FROM graph_nodes WHERE kb_id=? AND {clause}",
                    (kb_id, *params),
                )
            for row in rows:
                found[str(row["node_id"])] = decode(row)
        return found

    def nodes_matching(
        self,
        kb_id: str,
        subquery: str,
        params: Iterable[Any],
        materialized: bool = False,
    ) -> dict[str, dict[str, Any]]:
        decode = node_attrs_dict if materialized else node_attrs
        found: dict[str, dict[str, Any]] = {}
        with planner_settings(**read_ahead(self.state)):
            rows = self.state.rows(
                f"SELECT * FROM graph_nodes WHERE kb_id=? AND node_id = ANY(ARRAY({subquery})) "
                "ORDER BY node_id",
                (kb_id, *params),
            )
        for row in rows:
            found[str(row["node_id"])] = decode(row)
        return found

    def out_edges(
        self,
        kb_id: str,
        sources: Iterable[str],
        targets: Iterable[str] | None = None,
        priority_types: Sequence[str] = (),
        limit_per_source: int | None = None,
        keys_only: bool = False,
    ) -> dict[str, list[tuple[str, str, dict[int, Any]]]]:
        grouped: dict[str, list[tuple[str, str, dict[int, Any]]]] = {}
        target_batches: list[list[str] | None]
        if targets is None:
            target_batches = [None]
        else:
            target_batches = [batch for batch in _batched(sorted(set(targets))) if batch]
        dialect = self.state.dialect
        for batch in _batched(list(sources)):
            if not batch:
                continue
            source_clause, source_params = dialect.in_clause("source", batch)
            for target_batch in target_batches:
                where = f"kb_id=? AND {source_clause}"
                params: list[Any] = [kb_id, *source_params]
                if target_batch is not None:
                    target_clause, target_params = dialect.in_clause("target", target_batch)
                    where += f" AND {target_clause}"
                    params.extend(target_params)
                if target_batch is None and limit_per_source is not None:
                    rows = bounded_rows(
                        self.state,
                        kb_id,
                        batch,
                        priority_types,
                        int(limit_per_source),
                        keys_only=keys_only,
                    )
                elif not priority_types and limit_per_source is None:
                    rows = self.state.rows(
                        f"SELECT * FROM graph_edges WHERE {where}"
                        " ORDER BY source, target, type, seq",
                        tuple(params),
                    )
                else:
                    statement = ranked_frontier(where, priority_types, limit_per_source is not None)
                    params = [*priority_types, *params]
                    if limit_per_source is not None:
                        params.append(int(limit_per_source))
                    rows = self.state.rows(statement, tuple(params))
                current: tuple[str, str] | None = None
                edge_map: dict[int, Any] = {}
                for row in rows:
                    pair = (str(row["source"]), str(row["target"]))
                    if pair != current:
                        current, edge_map = pair, {}
                        grouped.setdefault(pair[0], []).append((pair[0], pair[1], edge_map))
                    edge_map[len(edge_map)] = edge_attrs(row)
        return grouped

    def iter_nodes(self, kb_id: str) -> Iterator[tuple[str, dict[str, Any]]]:
        for row in self._stream("graph_nodes", ("node_id",), kb_id, _NODE_READ):
            yield str(row["node_id"]), node_attrs_dict(row)

    def filtered_nodes(
        self,
        kb_id: str,
        *,
        node_type: str,
        source_id: str | None = None,
        relative_path: str | None = None,
        limit: int = 2001,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        where = ["kb_id=?", "type=?"]
        params: list[Any] = [kb_id, node_type]
        for key, value in (("source_id", source_id), ("relative_path", relative_path)):
            if value:
                where.append(f"{key}=?")
                params.append(value)
        params.append(max(1, int(limit)))
        for row in self.state.rows(
            f"SELECT {','.join(_NODE_READ)} FROM graph_nodes WHERE {' AND '.join(where)} "
            "ORDER BY node_id LIMIT ?",
            tuple(params),
        ):
            yield str(row["node_id"]), node_attrs_dict(row)

    def iter_edges(self, kb_id: str) -> Iterator[tuple[tuple[str, str], dict[int, dict]]]:
        current: tuple[str, str] | None = None
        parallel: dict[int, dict] = {}
        for row in self._stream("graph_edges", EDGE_KEY, kb_id, _EDGE_READ):
            pair = (str(row["source"]), str(row["target"]))
            if pair != current:
                if current is not None:
                    yield current, parallel
                current, parallel = pair, {}
            parallel[len(parallel)] = edge_attrs_dict(row)
        if current is not None:
            yield current, parallel

    def candidate_edges(
        self,
        kb_id: str,
        tokens: list[str],
        source_name: Any = None,
        limit: int = 2000,
    ) -> Iterator[tuple[tuple[str, str], dict[int, dict]]]:
        return graph_candidates.candidate_edges(self, kb_id, tokens, source_name, limit)

    def edge_types(self, kb_id: str) -> tuple[str, ...]:
        return graph_candidates.edge_types(self, kb_id)

    PAGE = 5_000

    def _stream(
        self,
        table: str,
        key: tuple[str, ...],
        kb_id: str,
        columns: tuple[str, ...] = ("*",),
    ) -> Iterator[Any]:
        select = ", ".join(columns)
        names = ", ".join(key)
        placeholders = ", ".join("?" for _ in key)

        def page_after(after: tuple | None) -> list[Any]:
            if after is None:
                sql = f"SELECT {select} FROM {table} WHERE kb_id=? ORDER BY {names} LIMIT ?"
                params: tuple = (kb_id, self.PAGE)
            else:
                sql = (
                    f"SELECT {select} FROM {table} WHERE kb_id=? AND ({names}) > ({placeholders})"
                    f" ORDER BY {names} LIMIT ?"
                )
                params = (kb_id, *after, self.PAGE)
            return self.state.rows(sql, params)

        def last_key(page: list[Any]) -> tuple:
            return tuple(page[-1][column] for column in key)

        if not self.state.backend.reads_from_any_thread():
            page = page_after(None)
            while page:
                yield from page
                if len(page) < self.PAGE:
                    return
                page = page_after(last_key(page))
            return
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="pheasant-graph-page") as pool:
            page = page_after(None)
            while page:
                ahead = None
                if len(page) == self.PAGE:
                    ahead = pool.submit(contextvars.copy_context().run, page_after, last_key(page))
                yield from page
                if ahead is None:
                    return
                page = ahead.result()
