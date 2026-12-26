from __future__ import annotations

from typing import Any

from pheasant.upkeep.registry import PERSON, WORKING, ExtensionUpkeep, Kept, Task


def _kept(kind: str, rule: str, *names: str) -> dict[str, Kept]:
    return {name: Kept("capture", kind, rule) for name in names}


def tasks(caretaker: Any) -> list[Task]:
    from pheasant_capture import browser_pages, trail

    return [
        Task("trail", "Reading trail", lambda: trail.prune(caretaker.state), 3600.0),
        Task("browser_jobs", "Pages for the browser", lambda: browser_pages.sweep(caretaker.state)),
    ]


UPKEEP = ExtensionUpkeep(
    tables={
        **_kept(
            PERSON,
            "stays until a person removes the capture",
            "capture_items",
            "capture_versions",
            "capture_highlights",
            "capture_events",
            "rescued_pages",
        ),
        **_kept(PERSON, "a person's own settings", "trail_settings"),
        **_kept(
            WORKING,
            "goes after the person's own time limit for their trail",
            "trail_events",
            "trail_sessions",
        ),
        **_kept(WORKING, "closed and trimmed by its own sweep", "browser_jobs"),
        **_kept(WORKING, "goes when its page job ends", "browser_job_tokens"),
    },
    tasks=tasks,
)
