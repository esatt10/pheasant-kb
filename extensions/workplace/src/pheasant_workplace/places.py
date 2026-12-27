from __future__ import annotations

from typing import Any

from pheasant.extensions import Places
from pheasant.services.schedule_places import PostRefused
from pheasant_workplace import slack, store
from pheasant_workplace.delivery import unclear


def reachable(services: Any, who: str) -> list[dict[str, Any]]:
    if not slack.configured()["bot_token"]:
        return []
    if not any(link.platform == "slack" for link in store.links(services, who)):
        return []
    here = services.knowledge_base()
    return [
        {"id": bound.channel_id, "label": f"#{(bound.label or bound.channel_id).lstrip('#')}"}
        for bound in store.bindings(services)
        if bound.platform == "slack"
        and (bound.knowledge_base or services.config.knowledge_base_id) == here
    ]


def people(_services: Any, channel: str) -> int | None:
    try:
        found = slack.call("conversations.info", channel=channel, include_num_members="true")
    except slack.SlackError:
        return None
    count = (found.get("channel") or {}).get("num_members")
    return int(count) if count else None


def plain(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def post(_services: Any, channel: str, text: str) -> None:
    try:
        slack.call(
            "chat.postMessage",
            channel=channel,
            text=slack.mrkdwn(plain(text)),
            unfurl_links="false",
        )
    except slack.SlackError as exc:
        if unclear(exc):
            raise
        raise PostRefused(str(exc)) from exc


PLACES = Places(reachable, post, people)
