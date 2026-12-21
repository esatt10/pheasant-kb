from __future__ import annotations

import json
from pathlib import Path
from typing import Any

UPLOAD = "upload"
HAND_ADDED = "hand_added"
KINDS = (UPLOAD, HAND_ADDED)
REMOVAL_REASONS = ("not_work", "other", None)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{number}: not JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"{path}:{number}: each line must be an object")
        records.append(value)
    return records


def _identifier(record: dict[str, Any], where: str) -> str:
    value = record.get("id")
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where}: id must be a non-empty string")
    return value


def validate_label(record: dict[str, Any]) -> dict[str, Any]:
    where = f"label {record.get('id')!r}"
    _identifier(record, where)
    kind = record.get("kind")
    if kind not in KINDS:
        raise ValueError(f"{where}: kind must be one of {', '.join(KINDS)}")
    if kind == UPLOAD and not isinstance(record.get("work"), bool):
        raise ValueError(f"{where}: an upload needs work: true or false")
    return record


def validate_outcome(record: dict[str, Any]) -> dict[str, Any]:
    where = f"outcome {record.get('id')!r}"
    _identifier(record, where)
    if record.get("removed_reason") not in REMOVAL_REASONS:
        raise ValueError(f"{where}: removed_reason must be not_work, other or null")
    return record


def _share(count: int, total: int) -> float | None:
    return round(count / total, 4) if total else None


def score(labels: list[dict[str, Any]], outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    labelled = [validate_label(record) for record in labels]
    outcome_by_id: dict[str, dict[str, Any]] = {}
    for record in outcomes:
        validate_outcome(record)
        outcome_by_id[record["id"]] = record
    uploads = [record for record in labelled if record["kind"] == UPLOAD]
    added = [record for record in labelled if record["kind"] == HAND_ADDED]
    matched_uploads = [record for record in uploads if record["id"] in outcome_by_id]
    matched_added = [record for record in added if record["id"] in outcome_by_id]
    in_place = sum(
        1 for r in matched_uploads if outcome_by_id[r["id"]].get("in_place_day7") is True
    )
    removed = sum(
        1
        for r in matched_uploads
        if outcome_by_id[r["id"]].get("removed_by_user") is True
        and outcome_by_id[r["id"]].get("removed_reason") == "not_work"
    )
    already = sum(
        1 for r in matched_added if outcome_by_id[r["id"]].get("uploaded_by_trail") is True
    )
    return {
        "uploads": len(uploads),
        "hand_added": len(added),
        "matched": len(matched_uploads) + len(matched_added),
        "unmatched": len(labelled) - len(matched_uploads) - len(matched_added),
        "automatic_uploads_in_place_day7": _share(in_place, len(matched_uploads)),
        "uploads_removed_not_work": _share(removed, len(matched_uploads)),
        "hand_added_already_uploaded": _share(already, len(matched_added)),
    }
