from __future__ import annotations

TOOLS: dict[str, str] = {
    "bind_workplace_channel": (
        "Bind a Slack or Teams channel: @pheasant there answers from these sources only."
    ),
    "list_workplace_bindings": (
        "Slack and Teams channels bound to a knowledge base, with their sources."
    ),
    "set_notice_delivery": (
        "Send your watch, gap and ready-item notices to your linked Slack or Teams account.\n"
        "\n"
        "kinds: watch_change, watch_notice, gap_assigned, prepared ([] stops them).\n"
        "Quiet hours are HH:MM in tz."
    ),
    "unbind_workplace_channel": "Remove a channel's binding.",
}
