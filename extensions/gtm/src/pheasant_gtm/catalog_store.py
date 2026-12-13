"""Company rows and revisioned publications for one GTM catalog source."""

from __future__ import annotations

import json
from typing import Any

from pheasant_gtm.catalog import DEEP_PAGE_LIMIT

DOCUMENT = "company-context.md"
BATCH_SIZE = 20
# A failed company is checked again this long after the failure, whether or not
# it has an interval. Without one its interval is NULL, and the old arithmetic
# (now - (NULL - 900)) left checked_at NULL, which reads as never checked: every
# catalog sync, and the research service every few seconds, tried it again.
FAILURE_RETRY_SECONDS = 900


def path(company_id: str) -> str:
    return f"{company_id}/{DOCUMENT}"


def register(state: Any, source: str, company: str, settings: dict, interval: int | None) -> bool:
    """Add or update a company. ``interval`` None: a new company is researched
    only when asked, and an existing one keeps the interval it has."""

    payload = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    return bool(
        state.execute_returning(
            "INSERT INTO gtm_catalog_companies(source_id,company_id,settings_json,refresh_seconds) "
            "VALUES(?,?,?,CAST(? AS integer)) ON CONFLICT(source_id,company_id) DO UPDATE SET "
            "settings_json=excluded.settings_json, checked_at=NULL, removed_at=NULL, "
            "refresh_seconds=COALESCE(CAST(? AS integer),gtm_catalog_companies.refresh_seconds) "
            "WHERE gtm_catalog_companies.removed_at IS NOT NULL OR "
            "gtm_catalog_companies.settings_json::jsonb<>excluded.settings_json::jsonb OR "
            "gtm_catalog_companies.refresh_seconds IS DISTINCT FROM "
            "COALESCE(CAST(? AS integer),gtm_catalog_companies.refresh_seconds) "
            "RETURNING company_id",
            (source, company, payload, interval, interval, interval),
        )
    )


def remove(state: Any, source: str, company: str) -> bool:
    """Remove a company from sync listings while retaining its revisions and inputs."""
    return bool(
        state.execute_returning(
            "UPDATE gtm_catalog_companies SET removed_at=EXTRACT(EPOCH FROM clock_timestamp()), "
            "requested_at=NULL WHERE source_id=? AND company_id=? AND removed_at IS NULL "
            "RETURNING company_id",
            (source, company),
        )
    )


def add_cost(
    state: Any,
    source: str,
    company: str,
    kind: str,
    *,
    micros: int,
    calls: int,
    unpriced: int,
    day: str,
) -> None:
    """Add one research or describe pass's model cost to the company's day."""

    state.execute(
        "INSERT INTO gtm_catalog_costs"
        "(source_id,company_id,day,kind,micros,model_calls,unpriced_calls) "
        "VALUES(?,?,?,?,?,?,?) ON CONFLICT(source_id,company_id,day,kind) DO UPDATE SET "
        "micros=gtm_catalog_costs.micros+excluded.micros, "
        "model_calls=gtm_catalog_costs.model_calls+excluded.model_calls, "
        "unpriced_calls=gtm_catalog_costs.unpriced_calls+excluded.unpriced_calls",
        (source, company, day, kind, int(micros), int(calls), int(unpriced)),
    )


def company_costs(state: Any, kb_id: str, since_day: str) -> list[dict]:
    """Each catalog company's cost from ``since_day`` on, research and
    descriptions apart, most expensive first."""

    rows = state.rows(
        "SELECT k.source_id AS source, k.company_id AS company_id, k.kind AS kind, "
        "SUM(k.micros) AS micros, SUM(k.model_calls) AS calls, "
        "SUM(k.unpriced_calls) AS unpriced "
        "FROM gtm_catalog_costs k JOIN sources s ON s.id=k.source_id "
        "WHERE s.knowledge_base_id=? AND k.day>=? "
        "GROUP BY k.source_id, k.company_id, k.kind",
        (kb_id, since_day),
    )
    companies: dict[tuple[str, str], dict] = {}
    for row in rows:
        entry = companies.setdefault(
            (row["source"], row["company_id"]),
            {
                "source": row["source"],
                "company_id": row["company_id"],
                "micros": 0,
                "model_calls": 0,
                "unpriced_calls": 0,
                "by_kind": {},
            },
        )
        micros, calls, unpriced = (int(row[key] or 0) for key in ("micros", "calls", "unpriced"))
        entry["micros"] += micros
        entry["model_calls"] += calls
        entry["unpriced_calls"] += unpriced
        entry["by_kind"][row["kind"]] = {"micros": micros, "model_calls": calls}
    return sorted(companies.values(), key=lambda entry: (-entry["micros"], entry["company_id"]))


#: Companies a collection's description lists, enough for any catalog run by hand.
STATUS_LIMIT = 1000


def statuses(state: Any, source: str) -> tuple[list[dict], bool]:
    """Each company's standing: published, waiting, collecting or failed, and why.

    A failed company was never published (or keeps an earlier publication), so
    the catalog's query does not list it; this is where its reason is read.
    """

    rows = state.rows(
        "SELECT c.company_id,c.revision,c.checked_at,c.requested_at,a.sha256 AS indexed_revision,"
        "jsonb_exists(c.state_json::jsonb,'failed') AS failed,"
        "jsonb_exists(c.state_json::jsonb,'pending') AS collecting,"
        "c.state_json::jsonb->'failure' AS failure,"
        "CAST(p.profile_json AS jsonb)->'enrichment'->>'status' AS described,"
        "CAST(p.profile_json AS jsonb)->'enrichment'->>'reason' AS described_reason,"
        "CAST(p.profile_json AS jsonb)->'enrichment'->>'confidence' AS described_confidence,"
        "CAST(p.profile_json AS jsonb)->'enrichment'->>'confidence_reason' "
        "AS described_confidence_reason,"
        "CAST(p.profile_json AS jsonb)->'classification'->>'confidence_label' "
        "AS industry_confidence,"
        "(SELECT count(*) FROM jsonb_object_keys("
        "COALESCE(c.state_json::jsonb->'overrides','{}'::jsonb))) AS manual_values,"
        "(SELECT jsonb_agg(f.key ORDER BY f.key) FROM "
        "jsonb_each(CAST(p.profile_json AS jsonb)->'fields') f "
        "WHERE f.value->'manual'->>'outcome'='superseded') AS superseded,"
        "act.outcome='stopped' AND act.ended_at IS NOT NULL AS stopped "
        "FROM gtm_catalog_companies c LEFT JOIN gtm_catalog_publications p "
        "ON (p.source_id,p.company_id,p.revision)=(c.source_id,c.company_id,c.revision) "
        "LEFT JOIN artifacts a ON a.source_id=c.source_id "
        "AND a.relative_path=c.company_id||'/company-context.md' "
        "LEFT JOIN gtm_catalog_activity act "
        "ON (act.source_id,act.company_id)=(c.source_id,c.company_id) "
        'WHERE c.source_id=? AND c.removed_at IS NULL ORDER BY c.company_id COLLATE "C" LIMIT ?',
        (source, STATUS_LIMIT + 1),
    )
    companies = []
    for row in rows[:STATUS_LIMIT]:
        failure = row["failure"]
        failure = json.loads(failure) if isinstance(failure, str) else failure
        entry = {
            "company_id": row["company_id"],
            # A stopped run keeps its checkpoint and resumes when asked again.
            "status": "failed"
            if row["failed"]
            else "stopped"
            if row["collecting"] and row["stopped"]
            else "collecting"
            if row["collecting"]
            else "published"
            if row["indexed_revision"]
            else "waiting",
            "published": bool(row["indexed_revision"]),
            "publication_pending": bool(
                row["revision"] and row["revision"] != row["indexed_revision"]
            ),
            "checked_at": row["checked_at"],
            "refresh_requested": row["requested_at"] is not None,
        }
        if row["described"]:
            entry["description"] = {
                key: value
                for key, value in (
                    ("status", row["described"]),
                    ("reason", row["described_reason"]),
                    ("confidence", row["described_confidence"]),
                    ("confidence_reason", row["described_confidence_reason"]),
                )
                if value
            }
        if row["industry_confidence"]:
            entry["industry_confidence"] = row["industry_confidence"]
        if row["failed"] and isinstance(failure, dict):
            entry["failure"] = failure_summary(failure)
        if row["manual_values"]:
            entry["manual_values"] = int(row["manual_values"])
        superseded = row["superseded"]
        superseded = json.loads(superseded) if isinstance(superseded, str) else superseded
        if superseded:
            # A refresh replaced these manual values; each can be restored.
            entry["superseded_fields"] = superseded
        companies.append(entry)
    return companies, len(rows) > STATUS_LIMIT


def failure_summary(failure: dict) -> dict:
    """Why a company failed, without the run's whole error log."""

    errors = [error for error in failure.get("errors") or [] if isinstance(error, dict)]
    return {
        key: value
        for key, value in {
            "reason": failure.get("reason"),
            "at": failure.get("at"),
            "error": failure.get("error"),
            "identity": failure.get("identity"),
            "failed_reads": len(failure.get("failed_reads") or []) or None,
            "page_attempts": failure.get("page_attempts"),
            "last_errors": [
                {
                    "stage": error.get("stage"),
                    "target": error.get("target"),
                    "reason": error.get("reason"),
                }
                for error in errors[-3:]
            ]
            or None,
        }.items()
        if value is not None
    }


#: Which companies are due for research: one rule for `due`, the activity's
#: count of what is waiting, and a stop that skips them (`catalog_activity`).
#: Takes ``refresh_all, now, FAILURE_RETRY_SECONDS, now``.
DUE = (
    "(? OR checked_at IS NULL OR checked_at+refresh_seconds<=? OR "
    "(refresh_seconds IS NULL AND jsonb_exists(state_json::jsonb,'failed') "
    "AND checked_at+?<=?) OR "
    "(revision IS NOT NULL AND NOT jsonb_exists(state_json::jsonb,'failed') AND "
    "NOT jsonb_exists(state_json::jsonb->'snapshot','web_pages')))"
)


def due_params(now: float, refresh_all: bool = False) -> tuple:
    return (refresh_all, now, FAILURE_RETRY_SECONDS, now)


def due(state: Any, source: str, now: float, *, refresh_all: bool = False) -> list[dict]:
    return state.rows(
        "SELECT company_id,settings_json,state_json,requested_at,checked_at "
        f"FROM gtm_catalog_companies WHERE source_id=? AND removed_at IS NULL AND {DUE} "
        "ORDER BY requested_at NULLS LAST,checked_at NULLS FIRST,company_id LIMIT ?",
        (source, *due_params(now, refresh_all), BATCH_SIZE),
    )


# An operator's field values live in the company's state row under
# ``overrides`` (field -> {value, note, set_at, set_by}). Every checkpoint keeps
# them, and a publication records the ones it applied, so a change is
# republished by the next incremental sync without collecting anything.
_KEPT_OVERRIDES = (
    "CASE WHEN jsonb_exists(state_json::jsonb,'overrides') "
    "THEN jsonb_build_object('overrides',state_json::jsonb->'overrides') ELSE '{}'::jsonb END"
)
_OVERRIDES_CHANGED = (
    "COALESCE(c.state_json::jsonb->'overrides','{}'::jsonb) IS DISTINCT FROM "
    "COALESCE(p.evidence_json::jsonb->'overrides','{}'::jsonb)"
)


def outdated_reports(state: Any, source: str, version: str) -> list[dict]:
    return state.rows(
        "SELECT c.company_id,c.settings_json,c.state_json,c.requested_at "
        "FROM gtm_catalog_companies c JOIN gtm_catalog_publications p "
        "ON (p.source_id,p.company_id,p.revision)=(c.source_id,c.company_id,c.revision) "
        "WHERE c.source_id=? AND c.removed_at IS NULL "
        "AND c.checked_at IS NOT NULL AND c.requested_at IS NULL "
        "AND NOT jsonb_exists(c.state_json::jsonb, 'pending') "
        "AND NOT jsonb_exists(c.state_json::jsonb, 'failed') "
        "AND jsonb_exists(c.state_json::jsonb->'snapshot','web_pages') "
        "AND (p.evidence_json::jsonb->>'field_report_version' IS DISTINCT FROM CAST(? AS text) "
        f"OR {_OVERRIDES_CHANGED}) "
        "ORDER BY c.company_id LIMIT ?",
        (source, version, BATCH_SIZE),
    )


def describe_pending(state: Any, source: str) -> list[dict]:
    """Companies whose descriptions wait on pages an earlier pass indexed."""

    return state.rows(
        "SELECT company_id,settings_json,state_json,requested_at "
        "FROM gtm_catalog_companies WHERE source_id=? AND removed_at IS NULL "
        "AND checked_at IS NOT NULL "
        "AND requested_at IS NULL "
        "AND NOT jsonb_exists(state_json::jsonb, 'pending') "
        "AND NOT jsonb_exists(state_json::jsonb, 'failed') "
        "AND jsonb_exists(state_json::jsonb->'snapshot','web_pages') "
        "AND jsonb_exists(state_json::jsonb->'snapshot','describe_pending') "
        "ORDER BY company_id LIMIT ?",
        (source, BATCH_SIZE),
    )


def indexed(state: Any, source: str, company: str) -> bool:
    """Whether the company's current publication, and so its pages, is indexed."""

    return bool(
        state.rows(
            "SELECT 1 FROM gtm_catalog_companies c JOIN artifacts a ON a.source_id=c.source_id "
            "AND a.relative_path=c.company_id||'/'||? AND a.sha256=c.revision "
            "WHERE c.source_id=? AND c.company_id=? AND c.removed_at IS NULL",
            (DOCUMENT, source, company),
        )
    )


def unindexed_publication(state: Any, source: str) -> bool:
    """Whether a staged profile still needs to be committed by the indexer."""
    return bool(
        state.rows(
            "SELECT 1 FROM gtm_catalog_companies c WHERE c.source_id=? AND c.revision IS NOT NULL "
            "AND ((c.removed_at IS NULL AND NOT EXISTS "
            "(SELECT 1 FROM artifacts a WHERE a.source_id=c.source_id "
            "AND a.relative_path=c.company_id||'/'||? AND a.sha256=c.revision)) "
            "OR (c.removed_at IS NOT NULL AND EXISTS "
            "(SELECT 1 FROM artifacts a WHERE a.source_id=c.source_id "
            "AND a.relative_path=c.company_id||'/'||?))) LIMIT 1",
            (source, DOCUMENT, DOCUMENT),
        )
    )


def needs_publication(
    state: Any, source: str, company: str, *, indexed_revision: str | None = None
) -> bool:
    rows = state.rows(
        "SELECT checked_at IS NULL OR revision IS NULL OR "
        "(CAST(? AS text) IS NOT NULL AND revision IS DISTINCT FROM CAST(? AS text)) OR "
        "jsonb_exists(state_json::jsonb, 'pending') OR jsonb_exists(state_json::jsonb, 'failed') "
        "OR EXISTS (SELECT 1 FROM gtm_catalog_publications p WHERE "
        "(p.source_id,p.company_id,p.revision)=(c.source_id,c.company_id,c.revision) "
        f"AND {_OVERRIDES_CHANGED}) "
        "AS pending FROM gtm_catalog_companies c WHERE source_id=? AND company_id=? "
        "AND removed_at IS NULL",
        (indexed_revision, indexed_revision, source, company),
    )
    return not rows or rows[0]["pending"]


def checkpoint(state: Any, source: str, row: dict, record: dict) -> None:
    state.execute(
        "UPDATE gtm_catalog_companies SET "
        f"state_json=(CAST(? AS jsonb) || {_KEPT_OVERRIDES})::text "
        "WHERE source_id=? AND company_id=? AND settings_json=? AND removed_at IS NULL",
        (
            json.dumps(record, separators=(",", ":")),
            source,
            row["company_id"],
            row["settings_json"],
        ),
    )


def checked(state: Any, source: str, row: dict, now: float, *, failed: bool = False) -> None:
    state.execute(
        "UPDATE gtm_catalog_companies SET checked_at="
        "?-CASE WHEN ? AND refresh_seconds IS NOT NULL THEN refresh_seconds-? ELSE 0 END,"
        "requested_at=NULL "
        "WHERE source_id=? AND company_id=? AND settings_json=? AND removed_at IS NULL "
        "AND requested_at IS NOT DISTINCT FROM CAST(? AS double precision)",
        (
            now,
            failed,
            FAILURE_RETRY_SECONDS,
            source,
            row["company_id"],
            row["settings_json"],
            row["requested_at"],
        ),
    )


def request_all(state: Any, source: str) -> int:
    """Ask for every company of ``source`` to be researched again: what a
    ``full`` or ``repair`` sync means when the research service collects
    (`research_service`). An earlier request keeps its place in line."""

    return len(
        state.execute_returning(
            "UPDATE gtm_catalog_companies SET checked_at=NULL, "
            "requested_at=COALESCE(requested_at,EXTRACT(EPOCH FROM clock_timestamp())) "
            "WHERE source_id=? AND removed_at IS NULL RETURNING company_id",
            (source,),
        )
    )


def request_refresh(
    state: Any,
    source: str,
    company: str,
    *,
    deep: bool = False,
    product_page_limit: int | None = None,
    page_limit: int | None = None,
    excerpt_limit: int | None = None,
    enrichment: dict | None = None,
) -> bool:
    settings = "(settings_json::jsonb - 'product_refresh' - 'enrichment_refresh')"
    args: tuple = ()
    if product_page_limit is not None:
        settings = (
            f"(jsonb_set({settings},'{{target,product_page_limit}}',"
            "to_jsonb(CAST(? AS int))) || '{\"product_refresh\":true}'::jsonb)"
        )
        args = (product_page_limit,)
    elif deep:
        target = "(settings_json::jsonb->'target')"
        promoted = (
            f"(CASE WHEN {target}->>'job_limit' IN ('24', {target}->>'page_limit') "
            f"THEN {target} - 'job_limit' ELSE {target} END)"
        )
        settings = (
            f"(CASE WHEN {target}->>'depth'='deep' THEN {settings} ELSE "
            f"jsonb_set({settings},'{{target}}',{promoted} || "
            f"jsonb_build_object('depth','deep','page_limit',"
            f"GREATEST(CAST({target}->>'page_limit' AS integer),{DEEP_PAGE_LIMIT}))) END "
            ")"
        )
    for key, value in (("page_limit", page_limit), ("excerpt_limit", excerpt_limit)):
        if value is not None:
            settings = f"jsonb_set({settings},'{{target,{key}}}',to_jsonb(CAST(? AS int)))"
            args = (*args, value)
    if enrichment is not None:
        # The expression contains the earlier arguments, so bind the new value last.
        settings = f"jsonb_set({settings},'{{target,enrichment}}',CAST(? AS jsonb))"
        args = (*args, json.dumps(enrichment))
    if (
        product_page_limit is None
        and page_limit is None
        and (excerpt_limit is not None or (enrichment is not None and not deep))
    ):
        settings = f"({settings} || '{{\"enrichment_refresh\":true}}'::jsonb)"
    # Repeating an identical in-flight request keeps its place and lease.
    # Only a changed request or one made after completion starts another pass.
    return bool(
        state.execute_returning(
            "UPDATE gtm_catalog_companies SET "
            f"(settings_json, checked_at, requested_at)=(SELECT next.settings::text, "
            "CASE WHEN requested_at IS NULL OR settings_json::jsonb<>next.settings "
            "THEN NULL ELSE checked_at END, "
            "CASE WHEN requested_at IS NULL OR settings_json::jsonb<>next.settings "
            "THEN EXTRACT(EPOCH FROM clock_timestamp()) ELSE requested_at END "
            f"FROM (SELECT {settings} AS settings) next) "
            "WHERE source_id=? AND company_id=? AND removed_at IS NULL RETURNING company_id",
            (*args, source, company),
        )
    )


def prepare(
    state: Any,
    source: str,
    row: dict,
    revision: str,
    profile: dict,
    markdown: str,
    evidence: dict,
    snapshot: dict,
) -> bool:
    company = row["company_id"]
    # The old published revision is still readable until the ordinary writer
    # commits the replacement artifact. Keep both through a crash or cancel.
    staged = state.execute_returning(
        "WITH staged AS (UPDATE gtm_catalog_companies SET revision=?, "
        f"state_json=(CAST(? AS jsonb) || {_KEPT_OVERRIDES})::text "
        "WHERE source_id=? AND company_id=? AND removed_at IS NULL AND settings_json=? "
        "AND requested_at IS NOT DISTINCT FROM CAST(? AS double precision) "
        "RETURNING source_id, company_id, revision), published AS ("
        "INSERT INTO gtm_catalog_publications "
        "SELECT source_id,company_id,revision,?,?,? FROM staged ON CONFLICT DO NOTHING "
        "RETURNING revision) SELECT revision FROM staged",
        (
            revision,
            json.dumps({"snapshot": snapshot}, separators=(",", ":")),
            source,
            company,
            row["settings_json"],
            row["requested_at"],
            json.dumps(profile, separators=(",", ":")),
            markdown,
            json.dumps(evidence, separators=(",", ":")),
        ),
    )
    if not staged:
        return False
    state.execute(
        "DELETE FROM gtm_catalog_publications p WHERE p.source_id=? AND p.company_id=? "
        "AND p.revision<>? AND NOT EXISTS (SELECT 1 FROM artifacts a WHERE a.source_id=p.source_id "
        "AND a.relative_path=? AND a.sha256=p.revision) AND NOT EXISTS "
        "(SELECT 1 FROM gtm_catalog_companies c WHERE c.source_id=p.source_id AND "
        "c.company_id=p.company_id AND c.revision=p.revision)",
        (source, company, revision, path(company)),
    )
    return True


def settings(state: Any, source: str, company: str) -> dict | None:
    """The company's registered settings, or None when it is not in the catalog."""
    rows = state.rows(
        "SELECT settings_json FROM gtm_catalog_companies WHERE source_id=? AND company_id=? "
        "AND removed_at IS NULL",
        (source, company),
    )
    return json.loads(rows[0]["settings_json"]) if rows else None


def overrides(state: Any, source: str, company: str) -> dict | None:
    """The company's manual field values, or None when it is not in the catalog."""
    rows = state.rows(
        "SELECT COALESCE(state_json::jsonb->'overrides','{}'::jsonb) AS overrides "
        "FROM gtm_catalog_companies WHERE source_id=? AND company_id=? AND removed_at IS NULL",
        (source, company),
    )
    return rows[0]["overrides"] if rows else None


def set_overrides(
    state: Any, source: str, company: str, values: dict[str, dict], cleared: list[str]
) -> dict | None:
    """Set and clear manual field values in one statement. The merge reads the
    row it updates, so two operators' edits to different fields both land."""
    merged = (
        "((COALESCE(state_json::jsonb->'overrides','{}'::jsonb) || CAST(? AS jsonb)) "
        "- CAST(? AS text[]))"
    )
    rows = state.execute_returning(
        "UPDATE gtm_catalog_companies SET state_json=(CASE WHEN "
        f"{merged}='{{}}'::jsonb THEN state_json::jsonb - 'overrides' ELSE "
        f"jsonb_set(state_json::jsonb,'{{overrides}}',{merged}) END)::text "
        "WHERE source_id=? AND company_id=? AND removed_at IS NULL "
        "RETURNING COALESCE(state_json::jsonb->'overrides','{}'::jsonb) AS overrides",
        (json.dumps(values), cleared, json.dumps(values), cleared, source, company),
    )
    return rows[0]["overrides"] if rows else None


def listings(state: Any, source: str) -> list[dict]:
    # The sources file's digest is read out of the publication's compact JSON
    # text rather than parsed, so listing a large catalog parses nothing.
    return state.rows(
        "SELECT c.company_id,c.revision,(SELECT substring(p.evidence_json FROM "
        '\'"sources_sha256":"([0-9a-f]{64})"\') FROM gtm_catalog_publications p '
        "WHERE p.source_id=c.source_id AND p.company_id=c.company_id "
        "AND p.revision=c.revision) AS sources_sha256 "
        "FROM gtm_catalog_companies c WHERE c.source_id=? "
        "AND c.revision IS NOT NULL AND c.removed_at IS NULL ORDER BY c.company_id",
        (source,),
    )


def publication(state: Any, source: str, company: str, revision: str) -> dict:
    rows = state.rows(
        "SELECT profile_json,markdown,evidence_json FROM gtm_catalog_publications "
        "WHERE source_id=? AND company_id=? AND revision=?",
        (source, company, revision),
    )
    return dict(rows[0]) if rows else {}


def archive_inventory(state: Any, source: str) -> dict[str, tuple[dict, list[dict]]]:
    rows = state.rows(
        "SELECT company_id, (SELECT jsonb_object_agg(key, value - 'text') FROM "
        "jsonb_each(state_json::jsonb#>'{snapshot,web_pages}')) AS pages "
        ", state_json::jsonb#>'{snapshot,profile,source_outcomes}' AS outcomes "
        "FROM gtm_catalog_companies WHERE source_id=? AND revision IS NOT NULL "
        "AND removed_at IS NULL",
        (source,),
    )
    return {row["company_id"]: (row["pages"] or {}, row["outcomes"] or []) for row in rows}


def page(state: Any, source: str, company: str, reference: str) -> dict:
    rows = state.rows(
        "SELECT jsonb_extract_path(state_json::jsonb, 'snapshot', 'web_pages', ?) AS page "
        "FROM gtm_catalog_companies WHERE source_id=? AND company_id=?",
        (reference, source, company),
    )
    return (rows[0]["page"] or {}) if rows else {}
