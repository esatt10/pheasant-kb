from __future__ import annotations

from typing import Any

from pheasant.upkeep.registry import PERSON, WORKING, ExtensionUpkeep, Kept, Task


def _kept(kind: str, rule: str, *names: str) -> dict[str, Kept]:
    return {name: Kept("capture", kind, rule) for name in names}


def tasks(caretaker: Any) -> list[Task]:
    from pheasant_capture import browser_pages, trail
    from pheasant_capture.ai_history import upkeep as history

    return [
        Task("trail", "Reading trail", lambda: trail.prune(caretaker.state), 3600.0),
        Task("browser_jobs", "Pages for the browser", lambda: browser_pages.sweep(caretaker.state)),
        Task("ai_history", "AI history", lambda: history.sweep(caretaker.state), 3600.0),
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
        **_kept(
            PERSON,
            "stays until the person forgets it, or their own time limit for AI history",
            "ai_channels",
            "ai_groups",
            "ai_conversations",
            "ai_sessions",
            "ai_turns",
            "ai_turn_marks",
            "ai_tool_calls",
            "ai_refs",
            "ai_topics",
            "ai_topic_spans",
            "ai_changes",
        ),
        **_kept(PERSON, "hashes that keep a forgotten conversation from returning", "ai_forgotten"),
        **_kept(WORKING, "one row per person and product, rewritten in place", "ai_products"),
        **_kept(WORKING, "an unfinished import goes after a day", "ai_imports"),
    },
    tasks=tasks,
)
