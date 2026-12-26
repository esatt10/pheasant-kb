from __future__ import annotations

from pheasant.upkeep.registry import PERSON, WORKING, AgedRows, ExtensionUpkeep, Kept

EVENT_SECONDS = 86400.0


def _kept(kind: str, rule: str, *names: str) -> dict[str, Kept]:
    return {name: Kept("workplace", kind, rule) for name in names}


UPKEEP = ExtensionUpkeep(
    tables={
        **_kept(
            PERSON,
            "stays until a person unlinks the account or channel",
            "workplace_bindings",
            "workplace_links",
            "workplace_delivery",
        ),
        **_kept(
            PERSON,
            "a thread's history stays with the conversation",
            "workplace_conversations",
            "workplace_turns",
        ),
        **_kept(PERSON, "one row for each feed, replaced in place", "workplace_cursors"),
        **_kept(PERSON, "kept so a notice is never sent twice", "workplace_deliveries"),
        **_kept(WORKING, "goes when the code expires", "workplace_link_codes"),
        **_kept(WORKING, "goes a day after the message arrived", "workplace_events"),
    },
    aged=(
        AgedRows(
            "workplace_link_codes",
            "Expired link codes",
            "The code expired",
            "workplace_link_codes",
            "expires_at < ?",
            lambda env: (env.now.timestamp(),),
        ),
        AgedRows(
            "workplace_events",
            "Message receipts",
            "Older than a day",
            "workplace_events",
            "received_at < ?",
            lambda env: (env.now.timestamp() - EVENT_SECONDS,),
        ),
    ),
)
