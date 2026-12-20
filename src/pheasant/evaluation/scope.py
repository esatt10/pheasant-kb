from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from pheasant.registry import kb_names

LEDGER_ATTRIBUTE = "knowledge_base"

NOTHING = "~none~"


@dataclass(frozen=True)
class EvaluationScope:
    kb_id: str
    configured: str
    exclude_sources: list[str] = field(default_factory=list)
    source_names: list[str] | None = None

    @property
    def pooled(self) -> bool:
        return self.kb_id != self.configured


_ACTIVE: ContextVar[EvaluationScope | None] = ContextVar("pheasant_evaluation_scope", default=None)


def scope_for(state: Any, kb_id: str | None, configured: str) -> EvaluationScope:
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
