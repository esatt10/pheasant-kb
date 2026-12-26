from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from pheasant.upkeep.registry import DERIVED, PERSON, WORKING, ExtensionUpkeep, Kept

RUN_DAYS = 30
ENDED = (
    "updated_at < ? AND (lease_until IS NULL OR lease_until < ?) "
    "AND payload_json NOT LIKE '{\"compact\"%' "
    "AND CASE WHEN position('\\u0000' in payload_json) > 0 THEN FALSE "
    "ELSE CAST(payload_json AS json)->>'phase' = 'complete' END"
)
MEDIA_COLUMNS = (
    ("gtm_catalog_companies", "state_json"),
    ("gtm_catalog_publications", "evidence_json"),
    ("gtm_collection_state", "payload_json"),
    ("gtm_runs", "payload_json"),
)


def _kept(kind: str, rule: str, *names: str) -> dict[str, Kept]:
    return {name: Kept("gtm", kind, rule) for name in names}


def _ended(env: Any) -> tuple[str, str]:
    return (env.now - timedelta(days=RUN_DAYS)).isoformat(), env.now.isoformat()


def _count(env: Any) -> tuple[int, int]:
    row = env.state.rows(
        "SELECT COUNT(*) AS n, COALESCE(SUM(pg_column_size(payload_json)),0) AS b "
        f"FROM gtm_runs WHERE {ENDED}",
        _ended(env),
    )[0]
    return int(row["n"]), int(row["b"])


def _compact(env: Any, limit: int) -> tuple[int, int]:
    from pheasant_gtm import run_service, workflow
    from pheasant_gtm.run_store import RunStore

    done = size = 0
    rows = env.state.rows(
        f"SELECT kb_id, id FROM gtm_runs WHERE {ENDED} ORDER BY updated_at LIMIT ?",
        (*_ended(env), max(1, min(limit, 20))),
    )
    for row in rows:
        store = RunStore(env.state, row["kb_id"], None)
        lease = store.claim(row["id"])
        if lease is None:
            continue
        token, payload = lease
        before = len(json.dumps(payload))
        if payload.get("version") == workflow.CHECKPOINT_VERSION:
            kept = {
                "compact": True,
                "version": "report",
                "phase": "complete",
                "status": {
                    **run_service.status(store, row["id"]),
                    "busy": False,
                    "lease_until": None,
                },
                "report": run_service.report(store, row["id"]),
            }
        else:
            kept = {"compact": True, **payload}
        kept = json.loads(json.dumps(kept, default=str))
        if store.commit(row["id"], token, kept):
            done += 1
            size += max(0, before - len(json.dumps(kept)))
    return done, size


def rules() -> list[Any]:
    from pheasant.upkeep.rules import Tidy

    return [
        Tidy(
            "gtm_runs",
            "Working copies of company research",
            f"The research ended more than {RUN_DAYS} days ago; its report stays",
            _count,
            _compact,
        )
    ]


def media_in_use(state: Any) -> set[str]:
    used: set[str] = set()
    for table, column in MEDIA_COLUMNS:
        for row in state.rows(
            f"SELECT DISTINCT m[1] AS sha FROM {table}, "
            f"regexp_matches({column}, '[0-9a-f]{{64}}', 'g') AS m"
        ):
            used.add(str(row["sha"]))
    return used


UPKEEP = ExtensionUpkeep(
    tables={
        **_kept(
            PERSON,
            "published companies and their reports stay until a person removes them",
            "gtm_catalog_companies",
            "gtm_catalog_publications",
            "gtm_collection_state",
            "gtm_observations",
        ),
        **_kept(
            WORKING, "the report stays; the working copy goes 30 days after the end", "gtm_runs"
        ),
        **_kept(WORKING, "one row for each company, replaced in place", "gtm_catalog_activity"),
        **_kept(PERSON, "what each research pass did and cost", "gtm_catalog_passes"),
        **_kept(PERSON, "what each research pass did and cost", "gtm_catalog_costs"),
        **_kept(DERIVED, "one row for each question wording", "gtm_query_vectors"),
    },
    rules=rules,
    media_in_use=media_in_use,
)
