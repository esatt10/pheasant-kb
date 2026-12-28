from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from pheasant.services import ServiceContext
from pheasant.services.knowledge_bases import _iso, _now


def last_week(context: ServiceContext) -> dict[str, dict[str, Any]]:
    since, configured = _iso(_now() - timedelta(days=7)), context.config.knowledge_base_id
    try:
        total = context.state.rows(
            "SELECT COUNT(*) AS n, MAX(started_at) AS last FROM interaction_events "
            "WHERE started_at >= ?",
            (since,),
        )
        tagged = context.state.rows(
            "SELECT attributes_json, started_at FROM interaction_events WHERE started_at >= ? "
            "AND attributes_json LIKE ?",
            (since, '%"knowledge_base"%'),
        )
    except Exception:  # noqa: BLE001 - observation off or no ledger: no figures
        return {}
    out: dict[str, dict[str, Any]] = {}
    pooled_calls = 0
    for row in tagged:
        try:
            kb = json.loads(row["attributes_json"] or "{}").get("knowledge_base")
        except ValueError:
            continue
        if not kb or kb == configured:
            continue
        pooled_calls += 1
        entry = out.setdefault(str(kb), {"requests_7d": 0, "last_request_at": None})
        entry["requests_7d"] += 1
        if entry["last_request_at"] is None or str(row["started_at"]) > str(
            entry["last_request_at"]
        ):
            entry["last_request_at"] = row["started_at"]
    if total:
        out[configured] = {
            "requests_7d": max(0, int(total[0]["n"] or 0) - pooled_calls),
            "last_request_at": total[0]["last"],
        }
    return out
