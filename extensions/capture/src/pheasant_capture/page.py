from __future__ import annotations

from typing import Any

from pheasant.extensions import PageItem, PageKind, PageOffer, PageTab
from pheasant_capture import service


def _capture(context: Any, _kb: str, named: str) -> PageItem | None:
    held = service.get_capture(context, named)
    return PageItem(str(held.get("title") or held.get("url") or named), {"page": named})


OPEN_ONE = (
    PageOffer("Sum it up", "Summarize {name} in five points"),
    PageOffer("What else is like it?", "Which other pages cover the same as {name}?"),
)

TABS = (
    PageTab(
        "captures",
        "Captures",
        ("Saved pages", "Unread pages"),
        (PageKind("capture", "Saved page", "page", _capture, OPEN_ONE),),
        offers=(
            PageOffer("Save a page", begin="Save https://"),
            PageOffer("What did I save lately?", "What are the pages I saved lately about?"),
        ),
    ),
    PageTab(
        "trail",
        "Trail",
        ("Your trail", "Saved pages"),
        offers=(
            PageOffer("What did I read?", "What did I read lately, and what is it about?"),
            PageOffer("Keep it shorter", begin="Keep my trail for "),
        ),
    ),
    PageTab(
        "agent-research",
        "Agent research",
        ("Your trail", "What it learned"),
        offers=(PageOffer("What was looked up?", "What did my agents search for lately?"),),
    ),
    PageTab(
        "ai-history",
        "AI history",
        ("AI history",),
        offers=(
            PageOffer("What did I decide?", begin="@history what did I decide about "),
            PageOffer("Pause it", begin="Pause my AI history"),
        ),
    ),
)
