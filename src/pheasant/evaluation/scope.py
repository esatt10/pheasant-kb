"""Which knowledge base an evaluation batch measures, and what it may read.

A region holds one configured knowledge base and any pooled ones
(``services/knowledge_bases.py``). They share the interaction ledger, whose
``kb_id`` is the region's: a question asked in a pooled knowledge base is
told apart by the ``knowledge_base`` attribute the service layer puts on its
row (``services/retrieval.py``, ``services/assistant.py``). So a batch for
one knowledge base has to say three things the rest of the plane used to
take from ``config.knowledge_base_id``:

* the id its runs, cohorts, snapshots and report are filed under;
* which ledger rows are its questions (:func:`ledger_clause`);
* which sources its replayed searches may return (``source_names`` /
  ``exclude_sources``), the same rule ``services/kb_scope.scope`` applies
  to every live search.

The scope is ambient for the length of one batch (:func:`using`), because the
ledger is read in two modules several calls below the runner and threading a
parameter through each would change a dozen signatures for one clause. With
no scope active, every reader is exactly what it was: ``kb_id=?``.

With no pooled knowledge base the configured one's scope adds no clause and
no source filter, so a region that never creates one measures byte-identically.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from pheasant.registry import kb_names

#: The attribute a pooled knowledge base's ledger rows carry.
LEDGER_ATTRIBUTE = "knowledge_base"

#: A source no knowledge base can own, so an empty pooled one replays
#: against nothing rather than against the whole region (``kb_scope.NOTHING``).
NOTHING = "~none~"


@dataclass(frozen=True)
class EvaluationScope:
    """One batch's knowledge base and what it may read."""

    kb_id: str
    configured: str
    #: The pooled knowledge bases' sources, left out of the configured one.
    exclude_sources: list[str] = field(default_factory=list)
    #: A pooled knowledge base's own sources; ``None`` for the configured one.
    source_names: list[str] | None = None

    @property
    def pooled(self) -> bool:
        return self.kb_id != self.configured


_ACTIVE: ContextVar[EvaluationScope | None] = ContextVar("pheasant_evaluation_scope", default=None)


def scope_for(state: Any, kb_id: str | None, configured: str) -> EvaluationScope:
    """The scope of a batch for ``kb_id`` (the configured knowledge base when unset)."""

    target = (kb_id or "").strip() or configured
    if target == configured:
        try:
            foreign = kb_names.pooled_source_names(state, configured)
        except Exception:  # noqa: BLE001 - a store without pooled tables has none
            foreign = []
        return EvaluationScope(kb_id=target, configured=configured, exclude_sources=foreign)
    own = kb_names.owned_source_names(state, target, configured)
    return EvaluationScope(kb_id=target, configured=configured, source_names=own or [NOTHING])


@contextmanager
def using(scope: EvaluationScope | None) -> Iterator[None]:
    token = _ACTIVE.set(scope)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def active() -> EvaluationScope | None:
    return _ACTIVE.get()


def ledger_clause(kb_id: str, scope: EvaluationScope | None = None) -> tuple[list[str], list[Any]]:
    """The ``WHERE`` clauses that select ``kb_id``'s questions from the ledger.

    Rows are filed under the region's id; a pooled knowledge base's carry its
    id in their attributes. The configured knowledge base leaves those out,
    but only once a pooled one exists, so a region with none reads exactly as
    before.
    """

    scope = scope or active()
    if scope is None or scope.kb_id != kb_id:
        return ["kb_id=?"], [kb_id]
    tag = f"(NULLIF(attributes_json, '')::jsonb ->> '{LEDGER_ATTRIBUTE}')"
    if scope.pooled:
        return ["kb_id=?", f"{tag} = ?"], [scope.configured, scope.kb_id]
    if not scope.exclude_sources:
        return ["kb_id=?"], [kb_id]
    return ["kb_id=?", f"{tag} IS NULL"], [kb_id]


def count_questions(state: Any, scope: EvaluationScope, *, since: str | None = None) -> int:
    """How many answered questions the ledger holds for ``scope``.

    A question counts when it has text and returned at least one result: the
    rows a cohort is drawn from (``cohorts.py``).
    """

    clauses, params = ledger_clause(scope.kb_id, scope)
    clauses = [*clauses, "query_text IS NOT NULL", "query_text <> ''", "result_count >= 1"]
    if since:
        clauses.append("started_at >= ?")
        params = [*params, since]
    try:
        rows = state.rows(
            f"SELECT COUNT(*) AS n FROM interaction_events WHERE {' AND '.join(clauses)}",
            tuple(params),
        )
    except Exception:  # noqa: BLE001 - observation off: no ledger, no questions
        return 0
    return int(rows[0]["n"] or 0) if rows else 0
