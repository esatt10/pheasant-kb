from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

DEGRADED_AT_OR_BELOW_PERCENT = 50.0

MAX_RECORDED_UNREADABLE = 10_000

SCORED_STATUSES = frozenset({"healthy", "degraded"})

URL_SOURCE_TYPES = frozenset({"web_collection", "api"})

LOW_TEXT_TOKENS = 20

MAX_ERROR_CHARS = 300

SAMPLE = 5
_BATCH = 500


@dataclass(frozen=True)
class Failures:
    items: dict[str, tuple[str | None, str | None]]
    dropped: int
    unrecorded: int
    as_of: str | None


def percent(readable: int, unreadable: int) -> float | None:
    total = max(0, readable) + max(0, unreadable)
    if total == 0:
        return None
    return math.floor(max(0, readable) * 1000 / total) / 10


def status_for(score: float | None) -> str:
    if score is None or score > DEGRADED_AT_OR_BELOW_PERCENT:
        return "healthy"
    return "degraded"


def latest_events(state: Any, names: list[str]) -> dict[str, dict[str, Any]]:
    if not names:
        return {}
    marks = ",".join("(?)" for _ in names)
    rows = state.rows(
        f"SELECT e.* FROM (VALUES {marks}) AS wanted(name) CROSS JOIN LATERAL ("
        "SELECT * FROM sync_events WHERE source_id = CAST(wanted.name AS TEXT) "
        "ORDER BY finished_at DESC, started_at DESC, id DESC LIMIT 1) e",
        tuple(names),
    )
    found = {}
    for row in rows:
        event = dict(row)
        event["details"] = json.loads(event.pop("details_json") or "{}")
        error = event.pop("error_json")
        event["error"] = json.loads(error) if error else None
        found[str(event["source_id"])] = event
    return found


def _archived_paths(state: Any, names: list[str]) -> dict[str, set[str]]:
    if not names:
        return {}
    clause, params = state.dialect.in_clause("source_id", names)
    found: dict[str, set[str]] = {}
    for row in state.rows(
        f"SELECT source_id, relative_path FROM archived_documents WHERE {clause}", tuple(params)
    ):
        found.setdefault(str(row["source_id"]), set()).add(str(row["relative_path"]))
    return found


def current_failures(state: Any, source: dict[str, Any]) -> Failures | None:
    return failures_by_source(state, [source]).get(str(source["name"]))


def failures_by_source(
    state: Any,
    sources: list[dict[str, Any]],
    events: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Failures]:
    if events is None:
        events = latest_events(state, sorted({str(source["name"]) for source in sources}))
    scored = [
        source
        for source in sources
        if (events.get(str(source["name"])) or {}).get("status") in SCORED_STATUSES
    ]
    archived = _archived_paths(state, sorted({str(source["name"]) for source in scored}))
    return {
        name: _failures(source, events[name], archived.get(name, set()))
        for source in scored
        if (name := str(source["name"]))
    }


def _failures(source: dict[str, Any], event: dict[str, Any], held: set[str]) -> Failures:
    details = event.get("details") or {}
    failures = _recorded_failures(details)
    counted = int(details.get("unreadable_items") or len(failures))
    urls = _listed_urls(source)
    still = {
        path: (uri, error)
        for path, uri, error in failures
        if path not in held and (urls is None or not uri or uri in urls)
    }
    return Failures(
        items=still,
        dropped=len(failures) - len(still),
        unrecorded=max(0, counted - len(failures)),
        as_of=event.get("finished_at"),
    )


def source_health(state: Any, source: dict[str, Any]) -> dict[str, Any] | None:
    return health_by_source(state, [source]).get(str(source["name"]))


def health_by_source(
    state: Any,
    sources: list[dict[str, Any]],
    events: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    failures = failures_by_source(state, sources, events)
    names = sorted(failures)
    if not names:
        return {}
    clause, params = state.dialect.in_clause("source_id", names)
    documents = {
        str(row["source_id"]): int(row["n"] or 0)
        for row in state.rows(
            f"SELECT source_id, COUNT(*) AS n FROM artifacts WHERE {clause} GROUP BY source_id",
            tuple(params),
        )
    }
    from pheasant.persistence import rescued_pages

    rescued = _rescue_sources(state, names) if rescued_pages.present(state) else set()
    return {
        name: _health(
            failures[name],
            documents.get(name, 0),
            _held(state, name, list(failures[name].items)),
            rescued_pages.summary(state, name) if name in rescued else None,
        )
        for name in names
    }


def _rescue_sources(state: Any, names: list[str]) -> set[str]:
    clause, params = state.dialect.in_clause("source_id", names)
    return {
        str(row["source_id"])
        for row in state.rows(
            f"SELECT source_id FROM rescued_pages WHERE {clause} UNION "
            f"SELECT source_id FROM browser_jobs WHERE {clause}",
            (*params, *params),
        )
    }


def _health(
    failures: Failures, documents: int, stale: int, rescue: dict[str, Any] | None
) -> dict[str, Any]:
    readable = documents - stale
    unreadable = len(failures.items) + failures.unrecorded
    score = percent(readable, unreadable)
    return {
        **({"rescue": rescue} if rescue else {}),
        "percent": score,
        "status": status_for(score),
        "readable": readable,
        "unreadable": unreadable,
        "dropped": failures.dropped,
        "as_of": failures.as_of,
        "unreadable_sample": [
            {"path": path, "error": error}
            for path, (_, error) in list(failures.items.items())[:SAMPLE]
        ],
    }


def file_quality(
    *,
    held: bool,
    chunks: int = 0,
    tokens: int = 0,
    read_error: str | None = None,
    script_shell: bool = False,
    sensitive: dict[str, Any] | None = None,
    not_read: tuple[str, str] | None = None,
) -> dict[str, Any]:
    flags: list[dict[str, str]] = []
    if read_error is not None:
        if held:
            reason = (
                f"the last sync could not read it ({read_error}); the text served is "
                "from an earlier read"
            )
            flags.append(_flag("stale", "warning", reason))
        else:
            reason = (
                f"the last sync could not read it ({read_error}), and the index holds "
                "nothing for it"
            )
            flags.append(_flag("unreadable", "error", reason))
    if held:
        if script_shell:
            reason = (
                "its server sent a JavaScript application shell rather than page content; "
                "pheasant does not run page scripts, so the shell is what was indexed"
            )
            flags.append(_flag("script_shell", "warning", reason))
        if not_read is not None:
            state, why = not_read
            if state == "unreadable":
                reason = f"it could not be read: {why or 'no reason was recorded'}"
                flags.append(_flag("unreadable", "error", reason))
        elif chunks == 0:
            reason = (
                "no text was extracted from it: a scanned PDF, an image with no caption "
                "or an empty file reads this way"
            )
            flags.append(_flag("no_text", "warning", reason))
        elif tokens < LOW_TEXT_TOKENS:
            reason = f"only about {tokens} tokens of text were extracted from it"
            flags.append(_flag("little_text", "warning", reason))
    if sensitive:
        flags.append(_sensitive(sensitive))
    severities = {flag["severity"] for flag in flags}
    status = "error" if "error" in severities else "warning" if "warning" in severities else "ok"
    return {"status": status, "flags": flags}


def _sensitive(found: dict[str, Any]) -> dict[str, str]:
    count = int(found.get("count") or 0)
    outcome = str(found.get("outcome") or "")
    values = f"{count} sensitive value{'s' if count != 1 else ''}"
    if outcome in ("held", "blocked"):
        reason = (
            f"the content guard kept it out of the index for {values}; "
            "an Admin can release or erase it"
        )
        return _flag("sensitive", "error", reason)
    if outcome == "indexed_unmasked":
        reason = f"{values} found in its indexed text; a full sync of its source masks them"
        return _flag("sensitive", "warning", reason)
    if outcome == "flagged":
        reason = f"it holds {values} the content guard records but keeps"
        return _flag("recorded", "info", reason)
    return _flag("masked", "info", f"the content guard masked {values} when it was indexed")


def script_shells(state: Any, name: str) -> set[str]:
    from pheasant.sync.checkpoint_view import views

    view = views(state, [name]).get(name)
    return set(view.script_shells) if view is not None else set()


def _flag(code: str, severity: str, reason: str) -> dict[str, str]:
    return {"code": code, "severity": severity, "reason": reason}


def scored_status(status: Any, health: dict[str, Any] | None) -> Any:
    if health is not None and status in SCORED_STATUSES:
        return health["status"]
    return status


def _recorded_failures(details: dict[str, Any]) -> list[tuple[str, str | None, str | None]]:
    errors = {str(item["path"]): item.get("error") for item in details.get("unreadable") or []}
    recorded = details.get("unreadable_all")
    if recorded is not None:
        return [
            (str(entry[0]), entry[1], entry[2] if len(entry) > 2 else errors.get(str(entry[0])))
            for entry in recorded
        ]
    return [(path, None, error) for path, error in errors.items()]


def _listed_urls(source: dict[str, Any]) -> set[str] | None:
    if str(source.get("type")) not in URL_SOURCE_TYPES:
        return None
    raw = source.get("config_json")
    config = json.loads(raw) if isinstance(raw, str) and raw else source.get("config") or {}
    return set(config.get("urls") or [])


def _count(state: Any, sql: str, params: tuple) -> int:
    rows = state.rows(sql, params)
    return int(rows[0]["n"] or 0) if rows else 0


def _held(state: Any, name: str, paths: list[str]) -> int:
    held = 0
    for start in range(0, len(paths), _BATCH):
        batch = paths[start : start + _BATCH]
        marks = ",".join("?" for _ in batch)
        held += _count(
            state,
            f"SELECT COUNT(*) AS n FROM artifacts WHERE source_id=? AND relative_path IN ({marks})",
            (name, *batch),
        )
    return held


def rescue_reasons(details: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [
        (str(entry[0]), str(entry[1]), str(entry[2]))
        for entry in details.get("rescue_reasons") or []
        if isinstance(entry, list | tuple) and len(entry) >= 3
    ]
