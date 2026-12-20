"""Evaluated and learned per-query-class retrieval routing policies.

Learns arm weights and recommended depth/profile from evaluation & interaction
outcomes, gated through ``pheasant.decision.GateSet`` so a candidate policy is
promoted only when MRR/recall does not regress and p95 latency stays within
budget. Falls back deterministically to rule-based routing when unpromoted.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pheasant.decision import Gate, GateSet

QUERY_CLASSES = ("factoid", "procedural", "analytical", "tabular", "live")
DEFAULT_POLICY: dict[str, dict[str, Any]] = {
    "factoid": {
        "lexical": 1.2,
        "vector": 1.0,
        "graph": 0.4,
        "live": 0.8,
        "profile": "fast",
        "depth": "short",
    },
    "procedural": {
        "lexical": 1.0,
        "vector": 1.1,
        "graph": 1.0,
        "live": 0.5,
        "profile": "balanced",
        "depth": "medium",
    },
    "analytical": {
        "lexical": 0.8,
        "vector": 1.2,
        "graph": 1.3,
        "live": 0.6,
        "profile": "thorough",
        "depth": "long",
    },
    "tabular": {
        "lexical": 1.3,
        "vector": 0.7,
        "graph": 0.3,
        "live": 0.2,
        "profile": "fast",
        "depth": "short",
    },
    "live": {
        "lexical": 0.8,
        "vector": 0.8,
        "graph": 0.3,
        "live": 1.5,
        "profile": "fast",
        "depth": "short",
    },
}


@dataclass
class RoutingCandidate:
    policy_id: str
    weights: dict[str, dict[str, Any]] = field(default_factory=lambda: dict(DEFAULT_POLICY))
    mrr: float = 0.0
    baseline_mrr: float = 0.0
    p95_ms: float = 0.0
    max_p95_ms: float = 2000.0
    samples: int = 0


def classify_query_class(question: str) -> str:
    low = (question or "").lower()
    if any(w in low for w in ("sum ", "average ", "avg ", "count ", "table", "spreadsheet", "csv")):
        return "tabular"
    if any(w in low for w in ("latest", "today", "now", "current status", "@live")):
        return "live"
    if any(w in low for w in ("how do", "steps", "runbook", "configure", "deploy")):
        return "procedural"
    if any(w in low for w in ("compare", "tradeoff", "architecture", "analyze", "deep dive")):
        return "analytical"
    return "factoid"


def evaluate_candidate(candidate: RoutingCandidate) -> dict[str, Any]:
    """Gate a candidate routing policy using ``pheasant.decision.GateSet``."""
    gates = GateSet(
        gates=(
            Gate(
                name="mrr_non_regression",
                passed=candidate.mrr >= candidate.baseline_mrr,
                detail=f"mrr={candidate.mrr:.4f} vs baseline={candidate.baseline_mrr:.4f}",
            ),
            Gate(
                name="latency_p95_within_budget",
                passed=candidate.p95_ms <= candidate.max_p95_ms,
                detail=f"p95_ms={candidate.p95_ms:.1f} <= {candidate.max_p95_ms:.1f}",
            ),
            Gate(
                name="minimum_samples",
                passed=candidate.samples >= 5,
                detail=f"samples={candidate.samples} >= 5",
            ),
        )
    )
    return {
        "policy_id": candidate.policy_id,
        "promoted": bool(gates.all_passed),
        "gates": [{"name": g.name, "passed": g.passed, "detail": g.detail} for g in gates.gates],
        "weights": candidate.weights,
        "evaluated_at": datetime.now(UTC).isoformat(),
    }


def active_policy(state: Any) -> dict[str, Any]:
    try:
        raw = state.get_fingerprint("tuning:routing-policy")
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and parsed.get("promoted"):
                return parsed
    except Exception:  # noqa: BLE001 - fallback to deterministic defaults
        pass
    return {
        "policy_id": "default-rules-v1",
        "promoted": False,
        "weights": DEFAULT_POLICY,
        "gates": [],
        "evaluated_at": None,
    }


def save_policy(state: Any, result: dict[str, Any]) -> None:
    state.set_fingerprint(
        "tuning:routing-policy",
        str(result.get("policy_id") or "custom"),
        json.dumps(result, sort_keys=True),
    )
