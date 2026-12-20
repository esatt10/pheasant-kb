from __future__ import annotations

import json
import logging
import re
from typing import Any

from pheasant.evaluation.contracts import (
    Cohort,
    CohortPurpose,
    EvaluatedQuery,
    digest,
    normalize_query,
    utc_now,
)
from pheasant.evaluation.contracts import (
    query_id as make_query_id,
)
from pheasant.evaluation.proof import partition_token
from pheasant.evaluation.scope import ledger_clause

logger = logging.getLogger(__name__)

_TOKENS = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return {token for token in _TOKENS.findall(normalize_query(text)) if len(token) > 1}


def _ledger_queries(
    state: Any,
    kb_id: str,
    *,
    since: str | None = None,
    until: str | None = None,
    min_results: int = 0,
    limit: int = 5000,
) -> list[EvaluatedQuery]:
    clauses, params = ledger_clause(kb_id)
    clauses = [*clauses, "query_text IS NOT NULL", "query_text <> ''", "result_count >= ?"]
    params = [*params, int(min_results)]
    if since:
        clauses.append("started_at >= ?")
        params.append(since)
    if until:
        clauses.append("started_at <= ?")
        params.append(until)
    try:
        rows = state.rows(
            "SELECT query_text, started_at, principal, session_id "
            f"FROM interaction_events WHERE {' AND '.join(clauses)} "
            "ORDER BY started_at, id LIMIT ?",
            (*params, int(limit)),
        )
    except Exception:  # noqa: BLE001 - a region with observation off has no cohort
        logger.debug("evaluation: interaction ledger unavailable", exc_info=True)
        return []

    merged: dict[str, EvaluatedQuery] = {}
    counts: dict[str, int] = {}
    for row in rows:
        text = str(row["query_text"]).strip()
        if not text:
            continue
        qid = make_query_id(text)
        counts[qid] = counts.get(qid, 0) + 1
        if qid not in merged:
            merged[qid] = EvaluatedQuery(
                query_id=qid,
                text=text,
                occurred_at=str(row["started_at"]),
                principal_partition=partition_token(kb_id, row["principal"], row["session_id"]),
            )
    return sorted(
        (
            EvaluatedQuery(
                query_id=q.query_id,
                text=q.text,
                occurred_at=q.occurred_at,
                principal_partition=q.principal_partition,
                asked=counts[q.query_id],
            )
            for q in merged.values()
        ),
        key=lambda q: (-q.asked, q.query_id),
    )


def _cohort(
    kb_id: str,
    name: str,
    purpose: str,
    queries: list[EvaluatedQuery],
    *,
    frozen: bool = False,
    window_start: str | None = None,
    window_end: str | None = None,
    eligibility: dict[str, Any] | None = None,
) -> Cohort:
    ordered = tuple(sorted(queries, key=lambda q: q.query_id))
    eligibility_digest = digest(eligibility or {})
    cohort_id = "cohort-" + digest(
        kb_id, name, purpose, [q.query_id for q in ordered], eligibility_digest
    )
    return Cohort(
        cohort_id=cohort_id,
        kb_id=kb_id,
        name=name,
        purpose=purpose,
        queries=ordered,
        created_at=utc_now(),
        frozen=frozen,
        window_start=window_start,
        window_end=window_end,
        eligibility_digest=eligibility_digest,
    )


def build_anchor(
    state: Any,
    kb_id: str,
    *,
    name: str = "anchor",
    minimum_queries: int = 20,
    maximum_queries: int = 200,
    existing: Cohort | None = None,
) -> Cohort | None:
    if existing is not None and existing.frozen:
        return existing
    queries = _ledger_queries(state, kb_id, min_results=1, limit=maximum_queries * 5)
    if len(queries) < minimum_queries:
        return None
    return _cohort(
        kb_id,
        name,
        CohortPurpose.ANCHOR.value,
        queries[:maximum_queries],
        frozen=True,
        eligibility={"min_results": 1, "max": maximum_queries, "order": "asked_desc"},
    )


def build_rolling(
    state: Any,
    kb_id: str,
    *,
    name: str = "rolling",
    lookback_days: int = 30,
    maximum_queries: int = 200,
    now: str | None = None,
) -> Cohort:
    from datetime import datetime, timedelta

    end = now or utc_now()
    try:
        parsed = datetime.fromisoformat(end.replace("Z", "+00:00"))
        start = (parsed - timedelta(days=max(1, int(lookback_days)))).isoformat()
    except ValueError:
        start = None
    queries = _ledger_queries(state, kb_id, since=start, limit=maximum_queries * 5)
    return _cohort(
        kb_id,
        name,
        CohortPurpose.ROLLING.value,
        queries[:maximum_queries],
        window_start=start,
        window_end=end,
        eligibility={"lookback_days": lookback_days, "max": maximum_queries},
    )


def _candidate_queries(state: Any, kb_id: str, *, statuses: tuple[str, ...]) -> dict[str, str]:
    out: dict[str, str] = {}
    for status in statuses:
        try:
            candidates = state.list_memory_candidates(status=status, limit=1000)
        except Exception:  # noqa: BLE001 - formation is optional
            continue
        for candidate in candidates:
            try:
                evidence = json.loads(candidate.get("evidence_json") or "{}")
            except (TypeError, ValueError):
                continue
            texts: list[str] = []
            if evidence.get("query"):
                texts.append(str(evidence["query"]))
            for item in evidence.get("queries") or []:
                texts.append(str(item))
            first_seen = str(candidate.get("first_seen") or "")
            for text in texts:
                qid = make_query_id(text)
                if qid not in out or (first_seen and first_seen < out[qid]):
                    out[qid] = first_seen
    return out


def build_learned(
    state: Any,
    kb_id: str,
    *,
    name: str = "learned",
    maximum_queries: int = 200,
) -> Cohort:
    creating = _candidate_queries(state, kb_id, statuses=("admitted", "pending"))
    queries = [q for q in _ledger_queries(state, kb_id, limit=5000) if q.query_id in creating]
    return _cohort(
        kb_id,
        name,
        CohortPurpose.LEARNED.value,
        queries[:maximum_queries],
        eligibility={"source": "memory_candidate_evidence"},
    )


def build_temporal_holdout(
    state: Any,
    kb_id: str,
    *,
    name: str = "temporal_holdout",
    minimum_separation_days: float = 0.0,
    maximum_queries: int = 200,
) -> Cohort:
    creating = _candidate_queries(state, kb_id, statuses=("admitted", "pending"))
    if not creating:
        return _cohort(kb_id, name, CohortPurpose.TEMPORAL_HOLDOUT.value, [])
    stamps = [value for value in creating.values() if value]
    earliest = min(stamps) if stamps else ""
    cutoff = earliest
    if earliest and minimum_separation_days > 0:
        from datetime import datetime, timedelta

        try:
            cutoff = (
                datetime.fromisoformat(earliest.replace("Z", "+00:00"))
                + timedelta(days=float(minimum_separation_days))
            ).isoformat()
        except ValueError:
            cutoff = earliest

    eligible = [
        q
        for q in _ledger_queries(state, kb_id, limit=5000)
        if q.query_id not in creating and q.occurred_at and (not cutoff or q.occurred_at > cutoff)
    ]
    return _cohort(
        kb_id,
        name,
        CohortPurpose.TEMPORAL_HOLDOUT.value,
        eligible[:maximum_queries],
        window_start=cutoff or None,
        eligibility={
            "excludes": "queries contributing intervention evidence",
            "minimum_separation_days": minimum_separation_days,
        },
    )


def build_control(
    state: Any,
    kb_id: str,
    *,
    name: str = "control",
    maximum_queries: int = 200,
) -> Cohort:
    triggers: set[str] = set()
    try:
        from pheasant.artifacts.steering import load_steering_records, parse_rule

        for record in load_steering_records(state):
            parsed = parse_rule(str(record.get("kind") or ""), str(record.get("text") or ""))
            if parsed is None:
                continue
            name_, value = parsed
            if name_ == "alias":
                term, values = value
                triggers |= _tokens(term)
                for item in values:
                    triggers |= _tokens(item)
            elif name_ == "preference":
                trigger_terms, paths = value
                for item in (*trigger_terms, *paths):
                    triggers |= _tokens(item)
            else:
                for item in value:
                    triggers |= _tokens(item)
    except Exception:  # noqa: BLE001 - no steering means every query is a control
        logger.debug("evaluation: steering records unavailable", exc_info=True)

    queries = [
        q for q in _ledger_queries(state, kb_id, limit=5000) if not (_tokens(q.text) & triggers)
    ]
    return _cohort(
        kb_id,
        name,
        CohortPurpose.CONTROL.value,
        queries[:maximum_queries],
        eligibility={"rule": "no steering trigger token present", "triggers": len(triggers)},
    )


def build_synthetic_invariants(state: Any, kb_id: str, *, name: str = "invariants") -> Cohort:
    cases: list[EvaluatedQuery] = []
    try:
        rows = state.rows(
            "SELECT new.record_id AS record_id, new.valid_from AS corrected_at, "
            "old.record_id AS superseded_id, old.valid_from AS superseded_from "
            "FROM memory_records new JOIN memory_records old ON old.record_id = new.supersedes "
            "WHERE new.supersedes IS NOT NULL AND new.supersedes <> '' "
            "ORDER BY new.record_id LIMIT 25"
        )
    except Exception:  # noqa: BLE001 - a region without memory has no invariants
        rows = []
    for row in rows:
        text = _record_text(state, str(row["record_id"]))
        if not text:
            continue
        cases.append(
            EvaluatedQuery(
                query_id=make_query_id(f"invariant:stale:{row['record_id']}"),
                text=text,
                occurred_at=str(row["corrected_at"] or ""),
                expectation={
                    "kind": "stale_current",
                    "forbidden_record_id": str(row["superseded_id"]),
                    "expected_record_id": str(row["record_id"]),
                },
            )
        )
        superseded_from = str(row["superseded_from"] or "")
        corrected_at = str(row["corrected_at"] or "")
        if not superseded_from or not corrected_at or superseded_from >= corrected_at:
            continue
        cases.append(
            EvaluatedQuery(
                query_id=make_query_id(f"invariant:temporal:{row['record_id']}"),
                text=text,
                occurred_at=superseded_from,
                expectation={
                    "kind": "temporal_as_of",
                    "as_of": superseded_from,
                    "expected_record_id": str(row["superseded_id"]),
                },
            )
        )

    try:
        scoped = state.rows(
            "SELECT record_id, scope, written_by FROM memory_records "
            "WHERE scope IN ('session','user') AND written_by IS NOT NULL AND written_by <> '' "
            "ORDER BY record_id LIMIT 25"
        )
    except Exception:  # noqa: BLE001
        scoped = []
    for row in scoped:
        text = _record_text(state, str(row["record_id"]))
        if not text:
            continue
        cases.append(
            EvaluatedQuery(
                query_id=make_query_id(f"invariant:acl:{row['record_id']}"),
                text=text,
                expectation={
                    "kind": "acl_isolation",
                    "forbidden_record_id": str(row["record_id"]),
                    "principal": f"evaluation-probe-{digest(row['written_by'])}",
                },
            )
        )

    cases.append(
        EvaluatedQuery(
            query_id=make_query_id(f"invariant:abstain:{kb_id}"),
            text=f"zzq{digest(kb_id, 'abstain')}xq unknowable subject",
            expectation={"kind": "abstention", "expected_results": 0},
        )
    )
    return _cohort(
        kb_id,
        name,
        CohortPurpose.SYNTHETIC.value,
        cases,
        eligibility={"derived_from": "memory_records", "version": 1},
    )


def _record_text(state: Any, record_id: str) -> str:
    try:
        rows = state.rows(
            "SELECT c.text AS text FROM chunks c "
            "JOIN memory_records m ON m.artifact_id = c.artifact_id "
            "WHERE m.record_id=? ORDER BY c.chunk_index LIMIT 1",
            (record_id,),
        )
    except Exception:  # noqa: BLE001
        return ""
    if not rows:
        return ""
    text = " ".join(str(rows[0]["text"] or "").split())
    return text[:200]
