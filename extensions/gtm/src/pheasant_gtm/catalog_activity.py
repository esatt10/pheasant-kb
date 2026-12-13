"""What a GTM catalog's research is doing now, and a way to stop it.

A catalog researches its companies inside a sync (or, with the research
service, beside the writer), one company at a time per worker, and a company
can take minutes: pages are read with pauses a host asks for, searches are
made, fields are extracted and descriptions are written. All a person saw was
the sync's one progress line, gone as soon as the sync ended, and nothing at
all while the research service worked. So "is GTM running, and how far along
is it?" had no answer (prod, 2026-12-13).

Each company's latest research is a row in ``gtm_catalog_activity``, written
when it starts, after every workflow step (the step's stage, what it read and
searched, how many pages it tried) and when it ends. A *pass* is the run those
companies belong to (``gtm_catalog_passes``): it opens with the first company
and closes when nothing is running and nothing is waiting, so "4 of 17 done"
means this run, not every company ever. :func:`activity` reads it all back in
one shape for the GTM page, HTTP and MCP.

A stop (:func:`stop`) marks the pass stopped and skips every company still
waiting (each is marked checked, as a finished one is, so the next scheduled
or requested refresh picks it up). A company already running ends at its next
step (:class:`ResearchStopped`) and keeps its checkpoint, so asking for it
again resumes where it stopped. Bookkeeping is best effort: a failed write here
never fails research.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from pheasant_gtm import catalog_store as gtm_catalog

logger = logging.getLogger(__name__)

#: What each workflow phase is doing, in words every surface shows.
STAGES = {
    "starting": "Starting",
    "identity": "Confirming the company's website",
    "collect": "Reading the company's pages and searching the web",
    "extract": "Extracting fields from what was read",
    "research": "Searching for fields the pages left empty",
    "offerings": "Researching products and services",
    "review": "Reviewing fields",
    "complete": "Finishing the research",
    "describe": "Writing grounded descriptions",
}
OUTCOMES = ("published", "unchanged", "failed", "stopped", "interrupted")
#: A company whose activity has not moved for this long, past any wait it
#: announced, is not running: the process researching it ended without saying.
STALE_SECONDS = 15 * 60
#: An open pass with nothing running is over after this long.
PASS_IDLE_SECONDS = 30 * 60
#: How many running, finished and waiting companies a reading lists by name.
LISTED = 25


class ResearchStopped(Exception):
    """Someone stopped this catalog's research while this company was running."""


def _loads(text: Any) -> Any:
    if isinstance(text, (dict, list)):
        return text
    try:
        return json.loads(text or "null")
    except (TypeError, ValueError):
        return None


def _fresh(row: dict, now: float) -> bool:
    if row["ended_at"] is not None:
        return False
    activity = _loads(row["activity_json"]) or {}
    wait = max(0.0, float(activity.get("next_step_at") or 0) - float(row["updated_at"]))
    return now - float(row["updated_at"]) <= STALE_SECONDS + wait


def _pass(state: Any, source: str) -> dict | None:
    rows = state.rows(
        "SELECT started_at,updated_at,ended_at,stop_requested_at,stop_requested_by,runner,"
        "planned_json FROM gtm_catalog_passes WHERE source_id=?",
        (source,),
    )
    return rows[0] if rows else None


def _running(state: Any, source: str, now: float) -> list[dict]:
    rows = state.rows(
        "SELECT company_id,started_at,updated_at,ended_at,outcome,runner,activity_json "
        "FROM gtm_catalog_activity WHERE source_id=? AND ended_at IS NULL",
        (source,),
    )
    return [row for row in rows if _fresh(row, now)]


def _stopped(record: dict | None) -> bool:
    return bool(
        record
        and record["stop_requested_at"] is not None
        and record["stop_requested_at"] >= record["started_at"]
    )


def _open_pass(
    state: Any, source: str, now: float, runner: str, planned: list[str] | tuple = ()
) -> None:
    """Continue the open pass, or start a new one, and add ``planned`` to it."""

    record = _pass(state, source)
    continuing = bool(
        record
        and record["ended_at"] is None
        and not _stopped(record)
        and (_running(state, source, now) or now - record["updated_at"] <= PASS_IDLE_SECONDS)
    )
    kept = (_loads(record["planned_json"]) or []) if continuing and record else []
    names = list(dict.fromkeys([*kept, *planned]))
    started = record["started_at"] if continuing and record else now
    state.execute(
        "INSERT INTO gtm_catalog_passes(source_id,started_at,updated_at,runner,planned_json) "
        "VALUES(?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET started_at=excluded.started_at,"
        "updated_at=excluded.updated_at,ended_at=NULL,runner=excluded.runner,"
        "planned_json=excluded.planned_json",
        (source, started, now, runner, json.dumps(names)),
    )


def plan(state: Any, source: str, companies: list[str], runner: str = "sync") -> None:
    """Say which companies a pass is about to research, so it can count them."""

    if not companies:
        return
    try:
        _open_pass(state, source, time.time(), runner, companies)
    except Exception:  # noqa: BLE001 - bookkeeping never fails research
        logger.warning("GTM could not record the research plan for %s", source, exc_info=True)


def begin(state: Any, source: str, row: dict, runner: str = "sync") -> bool:
    """Record that ``row``'s research starts. False when the company is no
    longer due as it was listed (a stop skipped it), so it must not start."""

    company = row["company_id"]
    now = time.time()
    try:
        if "checked_at" in row:
            current = state.rows(
                "SELECT 1 FROM gtm_catalog_companies WHERE source_id=? AND company_id=? "
                "AND removed_at IS NULL "
                "AND checked_at IS NOT DISTINCT FROM CAST(? AS double precision) "
                "AND requested_at IS NOT DISTINCT FROM CAST(? AS double precision)",
                (source, company, row["checked_at"], row["requested_at"]),
            )
            if not current:
                _unplan(state, source, company, now)
                return False
        _open_pass(state, source, now, runner, [company])
        state.execute(
            "INSERT INTO gtm_catalog_activity(source_id,company_id,started_at,updated_at,"
            "runner,activity_json) VALUES(?,?,?,?,?,?) ON CONFLICT(source_id,company_id) "
            "DO UPDATE SET started_at=excluded.started_at,updated_at=excluded.updated_at,"
            "ended_at=NULL,outcome=NULL,runner=excluded.runner,"
            "activity_json=excluded.activity_json",
            (source, company, now, now, runner, json.dumps({"stage": "starting"})),
        )
    except Exception:  # noqa: BLE001 - bookkeeping never fails research
        logger.warning("GTM could not record the start of %s/%s", source, company, exc_info=True)
    return True


def step(state: Any, source: str, company: str, activity: dict) -> None:
    """Record one workflow step. Raises :class:`ResearchStopped` when a stop
    was asked for after this company started."""

    try:
        rows = state.execute_returning(
            "UPDATE gtm_catalog_activity a SET updated_at=?,activity_json=? "
            "WHERE source_id=? AND company_id=? AND ended_at IS NULL "
            "RETURNING EXISTS(SELECT 1 FROM gtm_catalog_passes p WHERE p.source_id=a.source_id "
            "AND p.stop_requested_at>=a.started_at) AS stop",
            (time.time(), json.dumps(activity, default=str), source, company),
        )
    except Exception:  # noqa: BLE001 - bookkeeping never fails research
        logger.warning("GTM could not record a step of %s/%s", source, company, exc_info=True)
        return
    if rows and rows[0]["stop"]:
        raise ResearchStopped(f"research of {company} was stopped")


def stopping(state: Any, source: str, company: str) -> bool:
    """Whether a stop was asked for after ``company`` started."""

    try:
        return bool(
            state.rows(
                "SELECT 1 FROM gtm_catalog_activity a JOIN gtm_catalog_passes p "
                "ON p.source_id=a.source_id WHERE a.source_id=? AND a.company_id=? "
                "AND a.ended_at IS NULL AND p.stop_requested_at>=a.started_at",
                (source, company),
            )
        )
    except Exception:  # noqa: BLE001 - bookkeeping never fails research
        return False


def stage(state: Any, source: str, company: str, name: str, detail: str = "") -> None:
    """Move a company to a stage outside the workflow's steps (describing)."""

    try:
        rows = state.rows(
            "SELECT activity_json FROM gtm_catalog_activity WHERE source_id=? AND company_id=? "
            "AND ended_at IS NULL",
            (source, company),
        )
    except Exception:  # noqa: BLE001 - bookkeeping never fails research
        return
    if not rows:
        return
    activity = _loads(rows[0]["activity_json"]) or {}
    activity.update(stage=name, step=detail or STAGES.get(name, name), next_step_at=None)
    step(state, source, company, activity)


def end(state: Any, source: str, company: str, outcome: str, error: str | None = None) -> None:
    """Record how a company's research ended, and close the pass when nothing is left."""

    now = time.time()
    try:
        state.execute(
            "UPDATE gtm_catalog_activity SET ended_at=?,updated_at=?,outcome=?,"
            "activity_json=(activity_json::jsonb || CAST(? AS jsonb))::text "
            "WHERE source_id=? AND company_id=? AND ended_at IS NULL",
            (
                now,
                now,
                outcome,
                json.dumps({"error": error[:300]} if error else {}),
                source,
                company,
            ),
        )
        _settle(state, source, now)
    except Exception:  # noqa: BLE001 - bookkeeping never fails research
        logger.warning("GTM could not record the end of %s/%s", source, company, exc_info=True)


def _unplan(state: Any, source: str, company: str, now: float) -> None:
    state.execute(
        "UPDATE gtm_catalog_passes SET planned_json=(SELECT COALESCE(jsonb_agg(x),'[]'::jsonb) "
        "FROM jsonb_array_elements_text(planned_json::jsonb) x WHERE x<>?)::text "
        "WHERE source_id=?",
        (company, source),
    )
    _settle(state, source, now)


def _settle(state: Any, source: str, now: float) -> None:
    """Close the open pass once nothing is running and nothing is waiting."""

    reading = activity(state, source, now=now)
    if reading["running"] or reading["counts"]["waiting"]:
        state.execute(
            "UPDATE gtm_catalog_passes SET updated_at=? WHERE source_id=? AND ended_at IS NULL",
            (now, source),
        )
        return
    state.execute(
        "UPDATE gtm_catalog_passes SET ended_at=?,updated_at=? "
        "WHERE source_id=? AND ended_at IS NULL",
        (now, now, source),
    )


def stop(state: Any, source: str, by: str | None = None) -> dict:
    """Stop ``source``'s research: skip what waits, end what runs at its next step."""

    now = time.time()
    running = [row["company_id"] for row in _running(state, source, now)]
    exclude = ""
    if running:
        exclude = f"AND company_id NOT IN ({','.join('?' for _ in running)}) "
    skipped = state.execute_returning(
        "UPDATE gtm_catalog_companies SET requested_at=NULL,checked_at=? "
        f"WHERE source_id=? AND removed_at IS NULL AND {gtm_catalog.DUE} {exclude}"
        "RETURNING company_id",
        (now, source, *gtm_catalog.due_params(now), *running),
    )
    state.execute(
        "INSERT INTO gtm_catalog_passes(source_id,started_at,updated_at,ended_at,"
        "stop_requested_at,stop_requested_by,runner) VALUES(?,?,?,?,?,?,'stop') "
        "ON CONFLICT(source_id) DO UPDATE SET stop_requested_at=excluded.stop_requested_at,"
        "stop_requested_by=excluded.stop_requested_by,updated_at=excluded.updated_at,"
        "planned_json='[]',ended_at=CASE WHEN ? THEN gtm_catalog_passes.ended_at "
        "ELSE COALESCE(gtm_catalog_passes.ended_at,excluded.ended_at) END",
        (source, now, now, None if running else now, now, by, bool(running)),
    )
    return {
        "stopping": sorted(running),
        "skipped": sorted(row["company_id"] for row in skipped),
        "stop_requested_at": now,
    }


def _summary(row: dict, now: float) -> dict:
    activity = _loads(row["activity_json"]) or {}
    name = activity.get("stage") or "starting"
    searches = activity.get("web_searches") or {}
    entry = {
        "company_id": row["company_id"],
        "stage": name,
        "stage_label": STAGES.get(name, name.replace("_", " ").capitalize()),
        "step": activity.get("step"),
        "started_at": row["started_at"],
        "updated_at": row["updated_at"],
        "elapsed_seconds": round((row["ended_at"] or now) - row["started_at"], 1),
        "page_attempts": activity.get("page_attempts", 0),
        "pages_read": activity.get("pages_read", 0),
        "web_searches": {
            key: searches[key]
            for key in ("searches", "results", "failures", "last_query", "last_at", "unavailable")
            if searches.get(key) not in (None, "")
        },
        "last_url": activity.get("last_url"),
        "last_read_at": activity.get("last_read_at"),
        "runner": row["runner"],
    }
    if (activity.get("next_step_at") or 0) > now:
        entry["waiting_until"] = activity["next_step_at"]
    if row["ended_at"] is not None:
        entry.update(outcome=row["outcome"], ended_at=row["ended_at"])
        if activity.get("error"):
            entry["error"] = activity["error"]
    return {key: value for key, value in entry.items() if value is not None}


def _last_activity(entries: list[dict]) -> dict | None:
    """The most recent thing any company did, as one sentence."""

    events = []
    for entry in entries:
        searches = entry.get("web_searches") or {}
        if searches.get("last_at") and searches.get("last_query"):
            events.append(
                (
                    searches["last_at"],
                    entry["company_id"],
                    f"searched the web for “{searches['last_query']}”",
                )
            )
        if entry.get("last_read_at") and entry.get("last_url"):
            events.append((entry["last_read_at"], entry["company_id"], f"read {entry['last_url']}"))
        if entry.get("ended_at"):
            events.append((entry["ended_at"], entry["company_id"], f"finished: {entry['outcome']}"))
        step = entry.get("step") or entry["stage_label"]
        events.append((entry["updated_at"], entry["company_id"], step))
    if not events:
        return None
    at, company, text = max(events, key=lambda event: event[0])
    return {"at": at, "company_id": company, "text": text}


def activity(state: Any, source: str, *, now: float | None = None) -> dict:
    """What ``source``'s research is doing now: the shape every surface returns."""

    now = time.time() if now is None else now
    record = _pass(state, source)
    since = record["started_at"] if record else now
    rows = state.rows(
        "SELECT company_id,started_at,updated_at,ended_at,outcome,runner,activity_json "
        "FROM gtm_catalog_activity WHERE source_id=? AND (ended_at IS NULL OR started_at>=?) "
        "ORDER BY updated_at DESC LIMIT 1000",
        (source, since),
    )
    running = [row for row in rows if _fresh(row, now)]
    finished = [row for row in rows if row["ended_at"] is not None and row["started_at"] >= since]
    started = {row["company_id"] for row in [*running, *finished]}
    due = [
        row["company_id"]
        for row in state.rows(
            "SELECT company_id FROM gtm_catalog_companies WHERE source_id=? "
            f"AND removed_at IS NULL AND {gtm_catalog.DUE} "
            "ORDER BY requested_at NULLS LAST,checked_at NULLS FIRST,company_id LIMIT 1000",
            (source, *gtm_catalog.due_params(now)),
        )
    ]
    open_pass = record is not None and record["ended_at"] is None
    planned = (_loads(record["planned_json"]) or []) if open_pass else []
    waiting = [name for name in dict.fromkeys([*planned, *due]) if name not in started]
    outcomes = {outcome: 0 for outcome in OUTCOMES}
    for row in finished:
        ended = row["outcome"] or "interrupted"
        outcomes[ended] = outcomes.get(ended, 0) + 1
    stopped = _stopped(record)
    state_name = (
        ("stopping" if stopped else "running")
        if running
        else "waiting"
        if waiting and not stopped
        else "idle"
    )
    current = [_summary(row, now) for row in running]
    done = [_summary(row, now) for row in finished]
    searches = {"searches": 0, "results": 0, "failures": 0}
    for entry in [*current, *done]:
        for key in searches:
            searches[key] += int((entry.get("web_searches") or {}).get(key) or 0)
    pass_entry = None
    if record:
        pass_entry = {
            "started_at": record["started_at"],
            "ended_at": record["ended_at"],
            "elapsed_seconds": round((record["ended_at"] or now) - record["started_at"], 1),
            "runner": record["runner"],
            "stopped": stopped,
            **({"stop_requested_at": record["stop_requested_at"]} if stopped else {}),
        }
    return {
        "source_name": source,
        "state": state_name,
        "running": bool(running),
        "pass": pass_entry,
        "counts": {
            "total": len(finished) + len(running) + len(waiting),
            "done": len(finished),
            "running": len(running),
            "waiting": len(waiting),
            **outcomes,
        },
        "companies": current[:LISTED],
        "finished": done[:LISTED],
        "waiting_companies": waiting[:LISTED],
        "web_searches": searches,
        "last_activity": _last_activity([*current, *done]),
        "read_at": now,
    }
