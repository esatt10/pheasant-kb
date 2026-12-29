from __future__ import annotations

from typing import Any

from pheasant.services.agent_act import (
    LIST,
    MAPPING,
    SETTINGS,
    USE,
    YES,
    Take,
    Values,
    act,
    back,
    choice,
    pick,
    text,
)
from pheasant.services.errors import InvalidRequest
from pheasant_workplace import service, store

AREA = "Slack and Teams"


def _settings(context: Any, _kb: str, action: Values) -> str:
    service.update_settings(context, dict(action["values"]))
    return "Slack and Teams work that way now."


def _settings_back(context: Any, kb_id: str, action: Values) -> Values:
    held = store.settings(context)
    old = {key: held.get(key) for key in action["values"]}
    return back("workplace.settings", values=old)(context, kb_id, action)


def _bound(context: Any, _kb: str, value: Any) -> dict[str, Any]:
    held = pick(service.list_bindings(context)["bindings"], value, "channel", "label", "channel_id")
    named = held["label"] or held["channel_id"]
    return {
        "_settled": {
            "channel": named,
            "channel_id": held["channel_id"],
            "platform": held["platform"],
        }
    }


def _bind(context: Any, kb_id: str, action: Values) -> str:
    service.bind_channel(
        context,
        action["platform"],
        action["channel_id"],
        label=action.get("label") or "",
        knowledge_base=kb_id,
        sources=list(action.get("sources") or []),
    )
    return f"That channel asks {kb_id}."


def _unbind(context: Any, _kb: str, action: Values) -> str:
    service.unbind_channel(context, action["platform"], action["channel_id"])
    return f"{action['channel']} no longer asks a knowledge base."


def _linked(context: Any, _kb: str, value: Any) -> dict[str, Any]:
    rows = service.list_links(context)["links"]
    held = pick(rows, value, "chat account", "platform", "user_name", "user_id")
    kept = {key: held[key] for key in ("platform", "team_id", "user_id")}
    return {"_settled": {"account": held.get("user_name") or held["platform"], **kept}}


def _unlink(context: Any, _kb: str, action: Values) -> str:
    told = service.unlink(context, action["platform"], action["team_id"], action["user_id"])
    if not told["removed"]:
        raise InvalidRequest("That account is not linked any more.")
    return f"{action['account']} is no longer linked to you."


def _deliver(context: Any, _kb: str, action: Values) -> str:
    given = {
        key: action[key] for key in ("kinds", "quiet_start", "quiet_end", "tz") if key in action
    }
    if action.get("off"):
        given["kinds"] = []
    service.set_delivery(context, action["platform"], **given)
    return f"Your messages in {action['platform'].capitalize()} are changed."


_PLATFORM = choice("platform", "slack or teams", "slack", "teams", label="Where")

ACTIONS = (
    act(
        "settings",
        "Change how Slack and Teams work here, such as whether unbound channels may ask.",
        "Change how Slack and Teams work",
        "Change it",
        _settings,
        Take("values", "the settings", MAPPING),
        area=AREA,
        level=4,
        right=SETTINGS,
        undo="Set the old values",
        example="Let people ask in direct messages on Slack",
        covers=("PUT /workplace/settings",),
        whole=True,
        returns=_settings_back,
    ),
    act(
        "bind_channel",
        "Let a chat channel ask this knowledge base.",
        "Let a channel ask this knowledge base",
        "Let it",
        _bind,
        _PLATFORM,
        text("channel_id", "the channel's id"),
        text("label", "its name", needed=False),
        Take("sources", "only these sources", LIST, needed=False),
        area=AREA,
        level=4,
        right=SETTINGS,
        undo="Unbind the channel",
        example="Let the Slack channel C012 ask Handbook",
        covers=("PUT /workplace/bindings", "bind_workplace_channel"),
        warn="Everyone in the channel sees the answers.",
    ),
    act(
        "unbind_channel",
        "Stop a chat channel from asking a knowledge base.",
        "Stop {channel} from asking",
        "Stop it",
        _unbind,
        text("channel", "the channel", find=_bound, holds=("channel_id", "platform")),
        area=AREA,
        level=4,
        right=SETTINGS,
        undo="Bind it again",
        example="Unbind the channel general",
        covers=("DELETE /workplace/bindings", "unbind_workplace_channel"),
        whole=True,
    ),
    act(
        "unlink",
        "Unlink the person's own Slack or Teams account.",
        "Unlink {account}",
        "Unlink it",
        _unlink,
        text("account", "which account", find=_linked, holds=("platform", "team_id", "user_id")),
        area=AREA,
        level=4,
        right=USE,
        undo="No undo: link it again from the chat",
        example="Unlink my Slack account",
        covers=("DELETE /workplace/links",),
        whole=True,
    ),
    act(
        "messages",
        "Choose which messages the person gets in Slack or Teams, and quiet hours.",
        "Change your messages in {platform}",
        "Change them",
        _deliver,
        _PLATFORM,
        Take("kinds", "which kinds of message", LIST, needed=False),
        Take("off", "whether to stop them all", YES, needed=False, label="Stop them all"),
        text("quiet_start", "when quiet hours start, as HH:MM", needed=False),
        text("quiet_end", "when they end, as HH:MM", needed=False),
        text("tz", "the time zone", needed=False),
        area=AREA,
        level=3,
        right=USE,
        undo="Set them back",
        example="Stop my Slack messages between 18:00 and 08:00",
        covers=("PUT /workplace/delivery", "set_notice_delivery"),
        whole=True,
    ),
)

CHAT = "The chat app calls it and signs it; no person does."
PERSON_ONLY = {
    "POST /workplace/slack/events": CHAT,
    "POST /workplace/slack/actions": CHAT,
    "POST /workplace/teams/messages": CHAT,
    "POST /workplace/links/claim": "It proves the chat account is the person's own.",
}
