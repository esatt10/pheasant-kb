from __future__ import annotations

from typing import Any

from pheasant.extensions import PageItem, PageKind, PageOffer, PageTab
from pheasant_workplace import service


def _channel(context: Any, _kb: str, named: str) -> PageItem | None:
    held = [one for one in service.list_bindings(context)["bindings"] if one["channel_id"] == named]
    if len(held) != 1:
        return None
    [one] = held
    says = f"a {str(one['platform']).capitalize()} channel"
    return PageItem(str(one["label"] or named), {"channel": named}, says)


TAB = PageTab(
    "workplace",
    "Slack and Teams",
    ("Slack and Teams",),
    (
        PageKind(
            "channel",
            "Channel",
            "channel",
            _channel,
            (
                PageOffer(
                    "Unbind it", steps=({"do": "workplace.unbind_channel", "channel": "{channel}"},)
                ),
            ),
        ),
    ),
    offers=(
        PageOffer("Let a channel ask", begin="Let the Slack channel "),
        PageOffer("Quiet hours", begin="Stop my Slack messages between "),
    ),
)
