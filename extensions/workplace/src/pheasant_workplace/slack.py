"""Slack: the signed Events API request, and the few Web API calls pheasant makes.

No SDK: Slack's request signing is an HMAC and its Web API is form-encoded
HTTPS, both in the standard library, so the extension adds no dependency.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

API = "https://slack.com/api/"
#: Slack's own replay window for a signed request.
MAX_SKEW_SECONDS = 300
SIGNING_SECRET_ENV = "PHEASANT_SLACK_SIGNING_SECRET"
BOT_TOKEN_ENV = "PHEASANT_SLACK_BOT_TOKEN"
_MENTION = re.compile(r"<@[A-Z0-9]+(?:\|[^>]*)?>")
_LINK = re.compile(r"<(https?://[^|>]+)(?:\|([^>]+))?>")
_bot_user: dict[str, str] = {}


class SlackError(RuntimeError):
    """Slack refused a call or could not be reached."""


def configured() -> dict[str, bool]:
    return {
        "signing_secret": bool(os.environ.get(SIGNING_SECRET_ENV)),
        "bot_token": bool(os.environ.get(BOT_TOKEN_ENV)),
    }


def verify(
    body: bytes,
    timestamp: str | None,
    signature: str | None,
    *,
    secret: str | None = None,
    now: float | None = None,
) -> bool:
    """Whether ``body`` was signed by Slack with this app's signing secret, recently."""

    secret = secret if secret is not None else os.environ.get(SIGNING_SECRET_ENV, "")
    if not secret or not timestamp or not signature:
        return False
    try:
        sent = int(timestamp)
    except ValueError:
        return False
    if abs((now if now is not None else time.time()) - sent) > MAX_SKEW_SECONDS:
        return False
    base = b"v0:" + timestamp.encode("ascii") + b":" + body
    expected = "v0=" + hmac.new(secret.encode("utf-8"), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _post(method: str, data: dict[str, Any], token: str, timeout: float = 15.0) -> dict:
    """The single network hop; tests monkeypatch this."""

    body = urllib.parse.urlencode(
        {key: value for key, value in data.items() if value is not None}
    ).encode("utf-8")
    request = urllib.request.Request(
        API + method,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise SlackError(f"Slack could not be reached: {exc}") from exc


def call(method: str, **data: Any) -> dict[str, Any]:
    token = os.environ.get(BOT_TOKEN_ENV, "")
    if not token:
        raise SlackError(f"{BOT_TOKEN_ENV} is not set")
    answer = _post(method, data, token)
    if not answer.get("ok"):
        raise SlackError(f"Slack refused {method}: {answer.get('error') or 'unknown error'}")
    return answer


def bot_user_id() -> str:
    """This app's own user id, so its own messages and mentions can be told apart."""

    token = os.environ.get(BOT_TOKEN_ENV, "")
    if token not in _bot_user:
        _bot_user[token] = str(call("auth.test").get("user_id") or "")
    return _bot_user[token]


def clean(text: str) -> str:
    """A message's words with mentions removed and links unwrapped."""

    text = _MENTION.sub("", text or "")
    text = _LINK.sub(lambda match: match.group(2) or match.group(1), text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").strip()


def mrkdwn(text: str) -> str:
    """Markdown as Slack draws it: bold is one asterisk, links are <url|label>."""

    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text or "")
    text = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"<\2|\1>", text)
    return re.sub(r"^#{1,6}\s+(.*)$", r"*\1*", text, flags=re.MULTILINE)


class Outlet:
    """Where one Slack thread's replies go."""

    platform = "slack"
    #: An ephemeral message is seen by its one recipient, even in a channel.
    private_anywhere = True

    def __init__(self, channel: str, thread_ts: str, user: str) -> None:
        self.channel = channel
        self.thread_ts = thread_ts
        self.user = user

    def post(self, text: str) -> str:
        answer = call(
            "chat.postMessage",
            channel=self.channel,
            thread_ts=self.thread_ts,
            text=mrkdwn(text),
            unfurl_links="false",
        )
        return str(answer.get("ts") or "")

    def update(self, handle: str, text: str) -> None:
        if not handle:
            self.post(text)
            return
        call("chat.update", channel=self.channel, ts=handle, text=mrkdwn(text))

    def private(self, text: str) -> None:
        """Only the person who asked sees it (a link code)."""

        call(
            "chat.postEphemeral",
            channel=self.channel,
            user=self.user,
            thread_ts=self.thread_ts,
            text=mrkdwn(text),
        )

    def thread(self) -> list[dict[str, str]]:
        """Every message of the thread, oldest first, as ``{user, text, ts}``."""

        messages: list[dict[str, str]] = []
        cursor: str | None = None
        for _ in range(20):
            answer = call(
                "conversations.replies",
                channel=self.channel,
                ts=self.thread_ts,
                limit=200,
                cursor=cursor,
            )
            for message in answer.get("messages") or []:
                messages.append(
                    {
                        "user": str(message.get("user") or message.get("bot_id") or ""),
                        "text": clean(str(message.get("text") or "")),
                        "ts": str(message.get("ts") or ""),
                    }
                )
            cursor = (answer.get("response_metadata") or {}).get("next_cursor") or None
            if not cursor:
                break
        return messages


def user_name(user_id: str) -> str:
    """The person's name as Slack shows it, or their id when that needs a scope we lack."""

    try:
        user = call("users.info", user=user_id).get("user") or {}
    except SlackError:
        return user_id
    profile = user.get("profile") or {}
    return str(profile.get("display_name") or user.get("real_name") or user.get("name") or user_id)


def direct_message(user_id: str, text: str) -> None:
    """A notice in the person's direct messages with the app."""

    channel = call("conversations.open", users=user_id).get("channel") or {}
    call("chat.postMessage", channel=channel.get("id") or user_id, text=mrkdwn(text))


def incoming(event: dict[str, Any], team_id: str) -> dict[str, Any] | None:
    """The parts of an Events API event pheasant answers, or ``None`` to ignore it.

    A mention anywhere, or any message in a direct conversation with the app.
    Bots (pheasant's own replies included), edits and joins are ignored.
    """

    kind = event.get("type")
    if event.get("bot_id") or event.get("subtype"):
        return None
    direct = kind == "message" and event.get("channel_type") == "im"
    if kind != "app_mention" and not direct:
        return None
    user = str(event.get("user") or "")
    if not user:
        return None
    ts = str(event.get("ts") or "")
    return {
        "team": team_id,
        "channel": str(event.get("channel") or ""),
        "user": user,
        "text": clean(str(event.get("text") or "")),
        "thread": str(event.get("thread_ts") or ts),
        "direct": direct,
    }
