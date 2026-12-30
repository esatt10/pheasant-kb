from __future__ import annotations

from typing import Any

from pheasant.media import records, sponsors

ASK_SPONSORS = "ask_sponsors"


def seeks_sponsors(settings: Any, chosen: dict[str, Any], origin: str) -> bool:
    choice = chosen.get("sponsors") or "auto"
    return settings.sponsors != "keep" and (
        choice == "on" or (choice == "auto" and origin == "online")
    )


def look(job: Any, rows: list, shown: list[tuple[int, str]]) -> list[sponsors.Segment]:
    held = job.part("sponsors")
    if held is None:
        seeks = seeks_sponsors(job.tools.settings, job.tools.choices, job.row["origin"])
        if not seeks or not rows or job.tools.eyes is None:
            return []
        found = sponsors.find(rows, shown, job.tools.eyes.write)
        held = job.keep("sponsors", [segment.as_dict() for segment in found])
    return [
        sponsors.Segment(s["start_ms"], s["end_ms"], s["sponsor"], s["certainty"]) for s in held
    ]


def asks(segments: list[sponsors.Segment], duration: int) -> list[str]:
    sure = [s for s in segments if s.mark == "sure"]
    return [ASK_SPONSORS] if sponsors.share(sure, duration) > sponsors.ASK_SHARE else []


def marked_again(job: Any, record: dict[str, Any]) -> dict[str, Any]:
    rows = records.rows_from(job.part("words")["rows"])
    shown = [(int(u["start_ms"]), str(u["shown"])) for u in record["units"] if u.get("shown")]
    segments = look(job, rows, shown)
    units = []
    for unit in record["units"]:
        bare = {name: value for name, value in unit.items() if name != "sponsor"}
        found = sponsors.mark_for(segments, unit["start_ms"], unit["end_ms"])
        units.append({**bare, "sponsor": found.as_dict()} if found is not None else bare)
    notes = [note for note in record.get("notes") or [] if note != ASK_SPONSORS]
    return {**record, "units": units, "notes": notes + asks(segments, record["duration_ms"])}
