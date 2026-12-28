from __future__ import annotations

import contextvars
from dataclasses import dataclass
from typing import Any

from pheasant.persistence.graph_codec import _batched, _digest, node_attrs_dict

SINCE = (
    "NOT pg_visible_in_snapshot((xmin::text::bigint + ?::bigint - CASE WHEN "
    "xmin::text::bigint + ?::bigint > ?::bigint THEN 4294967296 ELSE 0 END)::text::xid8, "
    "?::pg_snapshot)"
)


DECIDES = (
    *("type", "label", "relative_path", "reference", "reference_type"),
    *("company_id", "email", "domain", "url"),
)


class StaleGraphInput(RuntimeError): ...


@dataclass
class LinkInput:
    kb_id: str
    version: str
    snapshot: str
    source: str = ""
    finishes: int | None = None
    graph: Any = None
    raced: bool = False


LINK_INPUT: contextvars.ContextVar[LinkInput | None] = contextvars.ContextVar(
    "link_input", default=None
)


def read(state: Any, kb_id: str) -> LinkInput:
    row = state.rows(
        "SELECT pg_current_snapshot()::text AS snapshot, node_fold, edge_fold, nodes, edges "
        "FROM (SELECT 1) one LEFT JOIN graph_generations ON kb_id=?",
        (kb_id,),
    )[0]
    folds = [row[name] for name in ("node_fold", "edge_fold", "nodes", "edges")]
    version = "" if folds[0] is None else _digest(*(str(value) for value in folds))[:16]
    return LinkInput(kb_id, version, str(row["snapshot"]))


def check(
    state: Any,
    kb_id: str,
    *,
    nodes: dict[str, str],
    removed: set[str],
    pairs: set[tuple[str, str]],
    drawn: set[tuple[str, str]],
) -> None:
    from pheasant.persistence import reconcile_outbox

    held = LINK_INPUT.get()
    if held is None:
        return
    if held.kb_id != kb_id:
        raise StaleGraphInput("Links were resolved for another knowledge base")
    if held.version != read(state, kb_id).version:
        held.raced = True
        now = int(state.rows("SELECT pg_current_xact_id()::text AS xid")[0]["xid"])
        epoch = now >> 32 << 32
        since = (epoch, epoch, now, held.snapshot)
        ends = {node for pair in drawn for node in pair} - nodes.keys()
        if (
            _another_pass_finished(state, held, since)
            or _node_changed(state, kb_id, dict.fromkeys(removed, "") | nodes, since)
            or _end_changed(state, held, ends)
            or _pair_changed(state, kb_id, pairs, since, held.graph.read_pairs)
            or _touching_changed(state, kb_id, removed, since)
        ):
            raise StaleGraphInput("The rows these links depend on changed while they were resolved")
    if held.finishes is not None:
        reconcile_outbox.mark_done(state, kb_id, held.source, held.finishes)


def _another_pass_finished(state: Any, held: LinkInput, since: tuple) -> bool:
    return bool(
        state.rows(
            "SELECT 1 FROM reconcile_outbox o WHERE o.kb_id=? AND o.source_id<>? "
            f"AND o.kind='links' AND {SINCE.replace('xmin', 'o.xmin')} AND (o.done_at IS NOT NULL "
            "OR EXISTS (SELECT 1 FROM sync_runs r WHERE r.source_id=o.source_id)) LIMIT 1",
            (held.kb_id, held.source, *since),
        )
    )


def _node_changed(state: Any, kb_id: str, nodes: dict[str, str], since: tuple) -> bool:
    return any(
        row["digest"] != nodes[str(row["node_id"])]
        for batch in _batched(sorted(nodes))
        for row in state.rows(
            "SELECT node_id, digest FROM graph_nodes WHERE kb_id=? "
            f"AND node_id = ANY(?::text[]) AND {SINCE}",
            (kb_id, batch, *since),
        )
    )


def _end_changed(state: Any, held: LinkInput, ends: set[str]) -> bool:
    for batch in _batched(sorted(ends)):
        clause, params = state.dialect.in_clause("node_id", batch)
        now = {
            str(row["node_id"]): node_attrs_dict(row)
            for row in state.rows(
                f"SELECT * FROM graph_nodes WHERE kb_id=? AND {clause}", (held.kb_id, *params)
            )
        }
        for node in batch:
            before = held.graph.held_node(node) or {}
            if node not in now or any(
                key in before and before[key] != now[node].get(key) for key in DECIDES
            ):
                return True
    return False


def _pair_changed(
    state: Any,
    kb_id: str,
    pairs: set[tuple[str, str]],
    since: tuple,
    read_pairs: set[tuple[str, str]],
) -> bool:
    for batch in _batched(sorted(pairs)):
        ends = [list(side) for side in zip(*batch, strict=True)]
        found = state.rows(
            f"SELECT held.source, held.target, bool_or({SINCE.replace('xmin', 'held.xmin')}) "
            "AS moved FROM unnest(?::text[],?::text[]) AS pair(source,target) "
            "JOIN graph_edges held ON held.kb_id=? AND held.source=pair.source "
            "AND held.target=pair.target GROUP BY held.source, held.target",
            (*since, *ends, kb_id),
        )
        if any(row["moved"] for row in found):
            return True
        kept = {(str(row["source"]), str(row["target"])) for row in found}
        if (read_pairs & set(batch)) - kept:
            return True
    return False


def _touching_changed(state: Any, kb_id: str, removed: set[str], since: tuple) -> bool:
    return any(
        state.rows(
            f"SELECT 1 FROM graph_edges WHERE kb_id=? AND {side} = ANY(?::text[]) "
            f"AND {SINCE} LIMIT 1",
            (kb_id, batch, *since),
        )
        for batch in _batched(sorted(removed))
        for side in ("source", "target")
    )
