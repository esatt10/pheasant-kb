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


def current_failures(state: Any, source: dict[str, Any]) -> Failures | None:
    from pheasant.persistence import archive

    name = str(source["name"])
    events = state.list_sync_events(name, limit=1)
    if not events or events[0].get("status") not in SCORED_STATUSES:
        return None
    event = events[0]
    details = event.get("details") or {}
    failures = _recorded_failures(details)
    counted = int(details.get("unreadable_items") or len(failures))
    held = {str(row["relative_path"]) for row in archive.for_source(state, name)}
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
    failures = current_failures(state, source)
    if failures is None:
        return None
    name = str(source["name"])
    documents = _count(state, "SELECT COUNT(*) AS n FROM artifacts WHERE source_id=?", (name,))
    stale = _held(state, name, list(failures.items))
    readable = documents - stale
    unreadable = len(failures.items) + failures.unrecorded
    score = percent(readable, unreadable)
    from pheasant.persistence import rescued_pages

    rescue = rescued_pages.summary(state, name)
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
        if chunks == 0:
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
    checkpoint = state.get_source_checkpoint(name) or {}
    shells: set[str] = set()
    for part in ("cursor", "high_watermark"):
        shells.update(str(url) for url in (checkpoint.get(part) or {}).get("script_shells") or [])
    return shells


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
