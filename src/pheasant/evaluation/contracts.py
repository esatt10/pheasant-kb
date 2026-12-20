from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from hashlib import blake2b
from typing import Any

EVALUATION_SCHEMA_VERSION = 1

_DIGEST_CHARS = 16

_WHITESPACE = re.compile(r"\s+")


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def digest(*parts: Any) -> str:
    hasher = blake2b(digest_size=_DIGEST_CHARS // 2)
    for part in parts:
        if isinstance(part, (dict, list, tuple)):
            encoded = json.dumps(part, sort_keys=True, separators=(",", ":"), default=str)
        else:
            encoded = "" if part is None else str(part)
        hasher.update(encoded.encode("utf-8"))
        hasher.update(b"\0")
    return hasher.hexdigest()


def normalize_query(text: str) -> str:
    return _WHITESPACE.sub(" ", (text or "").strip()).casefold()


def query_id(text: str) -> str:
    return f"query-{digest(normalize_query(text))}"


class Polarity(StrEnum):
    POSITIVE = "positive"
    NEGATIVE = "negative"
    UNKNOWN = "unknown"


class Strength(StrEnum):
    WEAK = "weak"
    MODERATE = "moderate"
    STRONG = "strong"
    CONCLUSIVE = "conclusive"

    @property
    def rank(self) -> int:
        return {"weak": 0, "moderate": 1, "strong": 2, "conclusive": 3}[self.value]


class Classification(StrEnum):
    DEMONSTRATED = "demonstrated"
    STRUCTURAL = "structural"
    DIAGNOSTIC = "diagnostic"
    OPERATIONAL = "operational"


class MetricStatus(StrEnum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"
    INFORMATIONAL = "informational"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    NOT_APPLICABLE = "not_applicable"


class CohortPurpose(StrEnum):
    ANCHOR = "anchor"
    ROLLING = "rolling"
    LEARNED = "learned"
    TEMPORAL_HOLDOUT = "temporal_holdout"
    CONTROL = "control"
    SYNTHETIC = "synthetic"


class TargetType(StrEnum):
    ARTIFACT = "artifact"
    MEMORY = "memory"
    FACT = "fact"
    RESPONSE = "response"
    ACTION = "action"
    QUERY = "query"


@dataclass(frozen=True)
class SnapshotManifest:
    snapshot_id: str
    kb_id: str
    created_at: str
    effective_as_of: str
    corpus: dict[str, Any] = field(default_factory=dict)
    graph: dict[str, Any] = field(default_factory=dict)
    retrieval: dict[str, Any] = field(default_factory=dict)
    memory: dict[str, Any] = field(default_factory=dict)
    security: dict[str, Any] = field(default_factory=dict)
    evaluation: dict[str, Any] = field(default_factory=dict)
    incomplete: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.incomplete

    def sections(self) -> dict[str, dict[str, Any]]:
        return {
            "corpus": self.corpus,
            "graph": self.graph,
            "retrieval": self.retrieval,
            "memory": self.memory,
            "security": self.security,
            "evaluation": self.evaluation,
        }

    def differences(self, other: SnapshotManifest) -> list[str]:
        out: list[str] = []
        mine, theirs = self.sections(), other.sections()
        for name in sorted(set(mine) | set(theirs)):
            left, right = mine.get(name, {}), theirs.get(name, {})
            for key in sorted(set(left) | set(right)):
                if left.get(key) != right.get(key):
                    out.append(f"{name}.{key}")
        return out

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["incomplete"] = list(self.incomplete)
        payload["schema_version"] = EVALUATION_SCHEMA_VERSION
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> SnapshotManifest:
        known = {k: v for k, v in payload.items() if k in cls.__dataclass_fields__}
        known["incomplete"] = tuple(known.get("incomplete") or ())
        return cls(**known)


@dataclass(frozen=True)
class Proof:
    proof_id: str
    kb_id: str
    query_id: str
    target_type: str
    target_id: str
    event_type: str
    polarity: str
    strength: str
    weight: float
    observed_at: str
    interaction_id: str | None = None
    snapshot_id: str | None = None
    principal_partition: str | None = None
    position: int | None = None
    exposed: bool = True
    outcome_reference: str | None = None
    supersedes_proof_id: str | None = None
    reason_code: str = ""
    multipliers: dict[str, float] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_row(cls, row: Any) -> Proof:
        data = dict(row)
        raw = data.pop("multipliers_json", None)
        try:
            multipliers = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            multipliers = {}
        data["multipliers"] = multipliers
        data["exposed"] = bool(data.get("exposed", 1))
        data["weight"] = float(data.get("weight") or 0.0)
        if data.get("position") is not None:
            data["position"] = int(data["position"])
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass(frozen=True)
class EvaluatedQuery:
    query_id: str
    text: str
    occurred_at: str | None = None
    principal_partition: str | None = None
    asked: int = 1
    expectation: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Cohort:
    cohort_id: str
    kb_id: str
    name: str
    purpose: str
    queries: tuple[EvaluatedQuery, ...] = ()
    created_at: str = ""
    frozen: bool = False
    window_start: str | None = None
    window_end: str | None = None
    eligibility_digest: str = ""

    @property
    def query_ids(self) -> tuple[str, ...]:
        return tuple(q.query_id for q in self.queries)

    @property
    def query_count(self) -> int:
        return len(self.queries)

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["queries"] = [q.as_dict() for q in self.queries]
        payload["query_count"] = self.query_count
        return payload


@dataclass(frozen=True)
class Variant:
    variant_id: str
    label: str
    memory_results: str = "auto"
    steering_kinds: tuple[str, ...] = ()
    tiers: tuple[str, ...] | None = None
    baseline_variant_id: str | None = None
    candidate_ids: tuple[str, ...] = ()
    excluded_record_ids: tuple[str, ...] = ()
    description: str = ""

    @property
    def configuration_digest(self) -> str:
        return digest(
            self.memory_results,
            sorted(self.steering_kinds),
            sorted(self.tiers or ()),
            sorted(self.candidate_ids),
            sorted(self.excluded_record_ids),
        )

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["steering_kinds"] = list(self.steering_kinds)
        payload["tiers"] = list(self.tiers) if self.tiers is not None else None
        payload["candidate_ids"] = list(self.candidate_ids)
        payload["excluded_record_ids"] = list(self.excluded_record_ids)
        payload["retrieval_configuration_digest"] = self.configuration_digest
        return payload


@dataclass(frozen=True)
class MetricScope:
    snapshot_id: str
    cohort_id: str | None = None
    variant_id: str | None = None
    query_id: str | None = None


@dataclass
class MetricResult:
    metric_id: str
    classification: str
    scope: MetricScope
    value: float | None
    formula: str
    substituted: str
    numerator: float | None = None
    denominator: float | None = None
    unit: str = "proportion"
    status: str = MetricStatus.INFORMATIONAL.value
    metric_version: int = 1
    optional: bool = False
    operands: dict[str, Any] = field(default_factory=dict)
    proof_ids: tuple[str, ...] = ()
    interaction_ids: tuple[str, ...] = ()
    artifact_ids: tuple[str, ...] = ()
    excluded_count: int = 0
    exclusion_reasons: dict[str, int] = field(default_factory=dict)
    threshold: float | None = None
    summary: str = ""
    supports_claim: str = ""
    does_not_support: str = ""

    def validate(self) -> list[str]:
        problems: list[str] = []
        if not self.formula:
            problems.append("missing formula")
        if not self.substituted:
            problems.append("missing substituted calculation")
        if not self.does_not_support:
            problems.append("missing limitation")
        valueless = {
            MetricStatus.INSUFFICIENT_EVIDENCE.value,
            MetricStatus.NOT_APPLICABLE.value,
        }
        if self.value is not None and self.denominator is None and self.status not in valueless:
            problems.append("published value with no denominator")
        if self.classification not in set(Classification):
            problems.append(f"unknown classification: {self.classification}")
        if self.status not in set(MetricStatus):
            problems.append(f"unknown status: {self.status}")
        return problems

    def as_dict(self) -> dict[str, Any]:
        return {
            "metric_id": self.metric_id,
            "metric_version": self.metric_version,
            "classification": self.classification,
            "optional": self.optional,
            "scope": asdict(self.scope),
            "result": {
                "value": self.value,
                "numerator": self.numerator,
                "denominator": self.denominator,
                "unit": self.unit,
                "status": self.status,
                "threshold": self.threshold,
            },
            "calculation": {
                "formula": self.formula,
                "substituted": self.substituted,
                "operands": self.operands,
            },
            "evidence": {
                "proof_ids": list(self.proof_ids),
                "interaction_ids": list(self.interaction_ids),
                "artifact_ids": list(self.artifact_ids),
                "excluded_count": self.excluded_count,
                "exclusion_reasons": dict(self.exclusion_reasons),
            },
            "interpretation": {
                "summary": self.summary,
                "supports_claim": self.supports_claim,
                "does_not_support": self.does_not_support,
            },
        }


@dataclass
class GateResult:
    gate_id: str
    passed: bool
    observed: float
    maximum: float
    detail: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)
