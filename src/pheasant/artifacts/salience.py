from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

HALF_LIFE_DAYS = 90.0

USE_WEIGHT = 0.5

OBSERVATION_WEIGHT = 0.5

SCOPE_WEIGHT = {"org": 1.25, "user": 1.0, "session": 0.6}


def _age_days(instant: str, now: datetime) -> float:
    if not instant:
        return 0.0
    try:
        moment = datetime.fromisoformat(str(instant).replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (now - moment).total_seconds() / 86400.0)


def salience(record: Any, *, now: datetime | None = None) -> float:
    instant = (now or datetime.now(tz=UTC)).astimezone(UTC)
    get = record.get if hasattr(record, "get") else lambda key, default=None: default

    instants = [
        str(value) for value in (get("asserted_at"), get("last_seen"), get("last_used_at")) if value
    ]
    age = _age_days(max(instants) if instants else "", instant)
    recency = math.pow(0.5, age / HALF_LIFE_DAYS)

    uses = max(0, int(get("uses") or 0))
    observations = max(0, int(get("observations") or 0))
    evidence = 1.0 + USE_WEIGHT * math.log1p(uses) + OBSERVATION_WEIGHT * math.log1p(observations)

    weight = SCOPE_WEIGHT.get(str(get("scope") or ""), 1.0)
    return round(recency * evidence * weight, 6)


def rank(records: list[Any], *, now: datetime | None = None) -> list[Any]:
    instant = (now or datetime.now(tz=UTC)).astimezone(UTC)
    return sorted(
        records,
        key=lambda record: (
            -salience(record, now=instant),
            str(record.get("record_id") if hasattr(record, "get") else ""),
        ),
    )


def over_capacity(records: list[Any], max_records: int | None, *, now: datetime | None = None):
    if not max_records or max_records <= 0 or len(records) <= max_records:
        return []
    return rank(records, now=now)[max_records:]


def _field(record: Any, key: str) -> str:
    get = record.get if hasattr(record, "get") else lambda _key, default=None: default
    return str(get(key) or "")


def over_scope_capacity(
    records: list[Any], caps: dict[str, int | None], *, now: datetime | None = None
) -> list[Any]:
    if not caps or not any(caps.values()):
        return []
    by_scope: dict[str, list[Any]] = {}
    for record in records:
        by_scope.setdefault(_field(record, "scope"), []).append(record)
    doomed: list[Any] = []
    for scope in sorted(by_scope):
        doomed.extend(over_capacity(by_scope[scope], caps.get(scope), now=now))
    return doomed


def over_subject_capacity(
    records: list[Any], max_per_subject: int | None, *, now: datetime | None = None
) -> list[Any]:
    if not max_per_subject or max_per_subject <= 0:
        return []
    by_subject: dict[str, list[Any]] = {}
    for record in records:
        subject = _field(record, "subject")
        if not subject:
            continue
        by_subject.setdefault(subject, []).append(record)
    doomed: list[Any] = []
    for subject in sorted(by_subject):
        doomed.extend(over_capacity(by_subject[subject], max_per_subject, now=now))
    return doomed
