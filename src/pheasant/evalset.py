from __future__ import annotations

import json
import secrets
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from hashlib import blake2b
from pathlib import Path
from typing import Any

EVALSET_FORMAT_VERSION = 1


@dataclass
class EvalCase:
    query: str
    modality: str
    session: str
    principal: str | None
    expected_ids: list[str] = field(default_factory=list)
    expected_paths: list[str] = field(default_factory=list)
    result_count: int = 0
    top_score: float | None = None
    answered_by_record: str | None = None
    asked: int = 1


def _token(value: str | None, salt: str) -> str | None:
    if not value:
        return None
    return blake2b(f"{salt}|{value}".encode(), digest_size=8).hexdigest()


def build_cases(
    state: Any,
    *,
    limit: int = 500,
    min_results: int = 0,
    salt: str | None = None,
) -> list[EvalCase]:
    salt = salt or secrets.token_hex(16)
    rows = state.rows(
        "SELECT query_text, modality, principal, session_id, result_ids_json, "
        "result_paths_json, result_count, top_score "
        "FROM interaction_events "
        "WHERE query_text IS NOT NULL AND query_text <> '' AND result_count >= ? "
        "ORDER BY started_at, id",
        (int(min_results),),
    )

    merged: dict[str, EvalCase] = {}
    asked: Counter[str] = Counter()
    for row in rows:
        query = str(row["query_text"]).strip()
        if not query:
            continue
        asked[query] += 1
        try:
            ids = [str(item) for item in json.loads(row["result_ids_json"] or "[]")]
            paths = [str(item) for item in json.loads(row["result_paths_json"] or "[]")]
        except (TypeError, ValueError):
            ids, paths = [], []
        merged[query] = EvalCase(
            query=query,
            modality=str(row["modality"] or ""),
            session=_token(row["session_id"], salt) or "",
            principal=_token(row["principal"], salt),
            expected_ids=ids,
            expected_paths=paths,
            result_count=int(row["result_count"] or 0),
            top_score=float(row["top_score"]) if row["top_score"] is not None else None,
        )

    for query, case in merged.items():
        case.asked = asked[query]
    ranked = sorted(merged.values(), key=lambda case: (-case.asked, case.query))
    return ranked[: max(1, int(limit))]


def attach_answers(state: Any, cases: list[EvalCase]) -> list[EvalCase]:
    try:
        candidates = state.list_memory_candidates(status="admitted", limit=500)
    except Exception:  # noqa: BLE001 - an eval set must build without formation
        return cases
    answers: dict[str, str] = {}
    for candidate in candidates:
        try:
            evidence = json.loads(candidate.get("evidence_json") or "{}")
        except (TypeError, ValueError):
            continue
        query = evidence.get("query")
        if query and candidate.get("record_id"):
            answers[str(query)] = str(candidate["record_id"])
    for case in cases:
        case.answered_by_record = answers.get(case.query)
    return cases


def write_cases(cases: list[EvalCase], target: Path) -> dict[str, Any]:
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "format_version": EVALSET_FORMAT_VERSION,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "cases": [asdict(case) for case in cases],
        "counts": {
            "cases": len(cases),
            "answered": sum(1 for case in cases if case.answered_by_record),
            "unanswered": sum(1 for case in cases if case.result_count == 0),
        },
        "note": (
            "Principals and sessions are per-export pseudonyms, not identifiers. "
            "Two exports cannot be joined to re-identify anyone."
        ),
    }
    target.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return payload["counts"] | {"path": str(target)}


def bootstrap(state: Any, target: Path, *, limit: int = 500) -> dict[str, Any]:
    cases = attach_answers(state, build_cases(state, limit=limit))
    return write_cases(cases, target)
