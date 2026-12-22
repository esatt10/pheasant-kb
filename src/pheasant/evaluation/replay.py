from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from pheasant.evaluation.contracts import Cohort, EvaluatedQuery, Variant

logger = logging.getLogger(__name__)

OVERFETCH = 3


@dataclass
class QueryReplay:
    query_id: str
    variant_id: str
    text: str
    ranked_ids: list[str] = field(default_factory=list)
    ranked_paths: list[str] = field(default_factory=list)
    memory_record_ids: list[str] = field(default_factory=list)
    arms: dict[str, list[str]] = field(default_factory=dict)
    scores: dict[str, float] = field(default_factory=dict)
    contributing_arms: dict[str, list[str]] = field(default_factory=dict)
    result_count: int = 0
    duration_ms: float = 0.0
    steering_applied: dict[str, Any] = field(default_factory=dict)
    stages: dict[str, Any] = field(default_factory=dict)
    failed: str = ""

    def rank_of(self, target_id: str) -> int | None:
        try:
            return self.ranked_ids.index(target_id) + 1
        except ValueError:
            return None

    def top(self, k: int) -> list[str]:
        return self.ranked_ids[:k]

    def as_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "variant_id": self.variant_id,
            "text": self.text,
            "ranked_ids": list(self.ranked_ids),
            "ranked_paths": list(self.ranked_paths),
            "memory_record_ids": list(self.memory_record_ids),
            "arms": {name: list(ids) for name, ids in self.arms.items()},
            "scores": dict(self.scores),
            "contributing_arms": {k: list(v) for k, v in self.contributing_arms.items()},
            "result_count": self.result_count,
            "duration_ms": round(self.duration_ms, 3),
            "steering_applied": self.steering_applied,
            "stages": self.stages,
            "failed": self.failed,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> QueryReplay:
        return cls(
            query_id=str(payload.get("query_id") or ""),
            variant_id=str(payload.get("variant_id") or ""),
            text=str(payload.get("text") or ""),
            ranked_ids=[str(item) for item in payload.get("ranked_ids") or []],
            ranked_paths=[str(item) for item in payload.get("ranked_paths") or []],
            memory_record_ids=[str(item) for item in payload.get("memory_record_ids") or []],
            arms={k: list(v) for k, v in (payload.get("arms") or {}).items()},
            scores={k: float(v) for k, v in (payload.get("scores") or {}).items()},
            contributing_arms={
                k: list(v) for k, v in (payload.get("contributing_arms") or {}).items()
            },
            result_count=int(payload.get("result_count") or 0),
            duration_ms=float(payload.get("duration_ms") or 0.0),
            steering_applied=dict(payload.get("steering_applied") or {}),
            stages=dict(payload.get("stages") or {}),
            failed=str(payload.get("failed") or ""),
        )


@dataclass
class VariantReplay:
    variant: Variant
    cohort_id: str
    results: dict[str, QueryReplay] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)

    @property
    def completed_ids(self) -> set[str]:
        return {qid for qid, result in self.results.items() if not result.failed}

    def latencies(self) -> list[float]:
        return sorted(r.duration_ms for r in self.results.values() if not r.failed)

    def as_dict(self) -> dict[str, Any]:
        return {
            "variant_id": self.variant.variant_id,
            "cohort_id": self.cohort_id,
            "results": [result.as_dict() for result in self.results.values()],
            "failures": dict(self.failures),
        }

    @classmethod
    def from_dict(cls, variant: Variant, payload: dict[str, Any]) -> VariantReplay:
        run = cls(variant=variant, cohort_id=str(payload.get("cohort_id") or ""))
        for item in payload.get("results") or []:
            replayed = QueryReplay.from_dict(item)
            if replayed.query_id:
                run.results[replayed.query_id] = replayed
        run.failures = {str(k): str(v) for k, v in (payload.get("failures") or {}).items()}
        return run


def shadow_records(candidates: list[dict[str, Any]], *, now: str) -> list[dict[str, Any]]:
    from pheasant.artifacts.steering import STEERING_KINDS

    out: list[dict[str, Any]] = []
    for candidate in candidates:
        kind = str(candidate.get("kind") or "")
        if kind not in STEERING_KINDS:
            continue
        out.append(
            {
                "record_id": str(candidate.get("id") or candidate.get("record_id") or ""),
                "scope": str(candidate.get("scope") or "org"),
                "subject": candidate.get("subject"),
                "kind": kind,
                "text": str(candidate.get("text") or ""),
                "valid_from": str(candidate.get("first_seen") or now),
                "valid_until": None,
                "supersedes": None,
                "written_by": candidate.get("written_by"),
                "tier": "hot",
            }
        )
    return out


class ReplayEngine:
    def __init__(
        self,
        searcher: Any,
        kb_id: str,
        *,
        graph: Any = None,
        security: Any = None,
        max_results: int = 10,
        mode: str = "hybrid",
        shadow: list[dict[str, Any]] | None = None,
        explain: bool = False,
        source_names: list[str] | None = None,
        exclude_sources: list[str] | None = None,
    ):
        self.searcher = searcher
        self.source_names = list(source_names) if source_names else None
        self.scope_excludes = list(exclude_sources or [])
        self.kb_id = kb_id
        self.graph = graph
        self.security = security
        self.max_results = max(1, int(max_results))
        self.mode = mode
        self.shadow = list(shadow or [])
        self.explain = bool(explain)
        from pheasant.artifacts.migration import retrieval_source_ids

        state = getattr(getattr(searcher, "store", None), "state", None)
        self.artifact_sources = retrieval_source_ids(state)
        if state is not None:
            self.artifact_sources = [
                source
                for source in self.artifact_sources
                if state.rows("SELECT 1 FROM artifacts WHERE source_id=? LIMIT 1", (source,))
            ]

    def _excluded(self, variant: Variant) -> list[str] | None:
        own = self.artifact_sources if variant.memory_results == "off" else None
        if not self.scope_excludes:
            return own
        return list(dict.fromkeys([*self.scope_excludes, *(own or [])]))

    def _policy(self, variant: Variant, query: EvaluatedQuery) -> dict[str, Any]:
        policy: dict[str, Any] = {"mode": variant.memory_results}
        if variant.tiers:
            policy["tiers"] = list(variant.tiers)
        expectation = query.expectation or {}
        if expectation.get("as_of"):
            policy["as_of"] = expectation["as_of"]
            policy["current_only"] = False
        return policy

    def replay_query(self, variant: Variant, query: EvaluatedQuery) -> QueryReplay:
        result = QueryReplay(
            query_id=query.query_id, variant_id=variant.variant_id, text=query.text
        )
        expectation = query.expectation or {}
        excluding = bool(variant.excluded_record_ids)
        fetch = self.max_results * OVERFETCH if excluding else self.max_results
        started = time.monotonic()
        try:
            payload = self.searcher.search_context(
                self.kb_id,
                query.text,
                mode=self.mode,
                max_results=fetch,
                graph=self.graph,
                security=self.security,
                principal=expectation.get("principal"),
                memory=self._policy(variant, query),
                exclude_sources=self._excluded(variant),
                source_names=self.source_names,
                steering_kinds=variant.steering_kinds,
                explain=self.explain,
                complete=True,
                extra_steering_records=(
                    shadow_records(self.shadow, now=query.occurred_at or "")
                    if variant.candidate_ids
                    else None
                ),
            )
        except Exception as exc:  # noqa: BLE001 - one query must not fail a run
            logger.warning(
                "evaluation: replay failed for %s under %s", query.query_id, variant.variant_id
            )
            result.failed = f"{type(exc).__name__}: {exc}"
            result.duration_ms = (time.monotonic() - started) * 1000.0
            return result
        result.duration_ms = (time.monotonic() - started) * 1000.0

        if skipped := payload.get("arms_skipped"):
            result.failed = f"arms skipped: {', '.join(skipped)}"
            return result

        items = list(payload.get("results") or [])
        if excluding:
            excluded = set(variant.excluded_record_ids)
            items = [
                item
                for item in items
                if str((item.get("memory") or {}).get("record_id") or "") not in excluded
            ]
        items = items[: self.max_results]

        for item in items:
            node_id = str(item.get("node_id") or item.get("chunk_id") or "")
            if not node_id:
                continue
            result.ranked_ids.append(node_id)
            path = str(item.get("relative_path") or item.get("path") or "")
            result.ranked_paths.append(path)
            score = item.get("score")
            if score is not None:
                result.scores[node_id] = float(score)
            retrieved_by = str(item.get("retrieved_by") or "")
            if retrieved_by:
                result.contributing_arms[node_id] = retrieved_by.split("+")
            record_id = str((item.get("memory") or {}).get("record_id") or "")
            if record_id:
                result.memory_record_ids.append(record_id)
        result.result_count = len(result.ranked_ids)
        counts = payload.get("counts") or {}
        stages = payload.get("stages") or {}
        result.stages = dict(stages)
        surviving = stages.get("surviving") or {}
        result.arms = {
            name: [str(item) for item in surviving.get(name, [])]
            for name in ("text", "vector", "graph")
            if int(counts.get(name) or 0) > 0 or surviving.get(name)
        }
        result.steering_applied = dict(payload.get("memory_steering") or {})
        return result

    def replay_variant(self, cohort: Cohort, variant: Variant) -> VariantReplay:
        run = VariantReplay(variant=variant, cohort_id=cohort.cohort_id)
        for query in cohort.queries:
            replayed = self.replay_query(variant, query)
            run.results[query.query_id] = replayed
            if replayed.failed:
                run.failures[query.query_id] = replayed.failed
        return run

    def replay_matrix(self, cohort: Cohort, variants: list[Variant]) -> dict[str, VariantReplay]:
        return {variant.variant_id: self.replay_variant(cohort, variant) for variant in variants}


def paired_ids(
    baseline: VariantReplay, treatment: VariantReplay
) -> tuple[list[str], dict[str, int]]:
    both = sorted(baseline.completed_ids & treatment.completed_ids)
    reasons: dict[str, int] = {}
    for qid in set(baseline.results) | set(treatment.results):
        if qid in both:
            continue
        if qid in baseline.failures and qid in treatment.failures:
            reasons["failed_in_both"] = reasons.get("failed_in_both", 0) + 1
        elif qid in baseline.failures:
            reasons["failed_in_baseline"] = reasons.get("failed_in_baseline", 0) + 1
        elif qid in treatment.failures:
            reasons["failed_in_treatment"] = reasons.get("failed_in_treatment", 0) + 1
        else:
            reasons["absent_from_one_run"] = reasons.get("absent_from_one_run", 0) + 1
    return both, reasons
