"""Microsoft Teams: the Bot Framework's signed activity, and replies through its connector.

No SDK: the incoming request carries an RS256 token verified against the Bot
Framework's published keys (with the same helpers Entra sign-in uses), and a
reply is one HTTPS call with a client-credentials token. ``cryptography`` is
already in the image; without it every request is refused rather than trusted.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from pheasant.security import entra

OPENID = "https://login.botframework.com/v1/.well-known/openidconfiguration"
ISSUER = "https://api.botframework.com"
SCOPE = "https://api.botframework.com/.default"
APP_ID_ENV = "PHEASANT_TEAMS_APP_ID"
APP_PASSWORD_ENV = "PHEASANT_TEAMS_APP_PASSWORD"
TENANT_ENV = "PHEASANT_TEAMS_TENANT_ID"
_AT = re.compile(r"<at>.*?</at>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_keys: dict[str, Any] = {"at": 0.0, "keys": {}, "forced": 0.0}
_token: dict[str, Any] = {"value": "", "expires": 0.0}
_lock = threading.Lock()


class TeamsError(RuntimeError):
    """The Bot Framework refused a call or could not be reached."""


def configured() -> dict[str, bool]:
    return {
        "app_id": bool(os.environ.get(APP_ID_ENV)),
        "app_password": bool(os.environ.get(APP_PASSWORD_ENV)),
    }


def _signing_keys(force: bool = False) -> dict[str, dict[str, Any]]:
    now = time.time()
    with _lock:
        fresh = now - _keys["at"] < entra.JWKS_TTL_SECONDS
        if fresh and not (force and now - _keys["forced"] >= entra.JWKS_MIN_REFRESH_SECONDS):
            return _keys["keys"]
        if force:
            _keys["forced"] = now
    try:
        document = entra._http_json(OPENID)
        jwks = entra._http_json(str(document["jwks_uri"]))
    except (entra.EntraUnavailable, KeyError) as exc:
        raise TeamsError(f"Bot Framework keys could not be read: {exc}") from exc
    keys = {str(key.get("kid")): key for key in jwks.get("keys") or [] if key.get("kid")}
    with _lock:
        _keys.update(at=now, keys=keys)
    return keys


def verify(
    authorization: str | None, activity: dict[str, Any], *, now: float | None = None
) -> bool:
    """Whether the request's token was issued by the Bot Framework for this app and activity."""

    app_id = os.environ.get(APP_ID_ENV, "")
    scheme, _, token = (authorization or "").partition(" ")
    if not app_id or scheme.lower() != "bearer" or token.count(".") != 2:
        return False
    head, body, signature = token.split(".")
    try:
        header = json.loads(entra._b64url(head))
        claims = json.loads(entra._b64url(body))
        raw_signature = entra._b64url(signature)
    except ValueError:
        return False
    if header.get("alg") != "RS256":
        return False
    kid = str(header.get("kid") or "")
    keys = _signing_keys()
    if kid not in keys:
        keys = _signing_keys(force=True)
    key = keys.get(kid)
    if key is None:
        return False
    channel = str(activity.get("channelId") or "")
    if channel and channel not in (key.get("endorsements") or [channel]):
        return False
    try:
        if not entra._rs256_valid(key, f"{head}.{body}".encode("ascii"), raw_signature):
            return False
    except entra.EntraUnavailable:
        return False
    moment = now if now is not None else time.time()
    skew = entra.CLOCK_SKEW_SECONDS
    audience = claims.get("aud")
    audiences = audience if isinstance(audience, list) else [audience]
    return (
        claims.get("iss") == ISSUER
        and app_id in audiences
        and float(claims.get("exp") or 0) + skew >= moment
        and float(claims.get("nbf") or 0) - skew <= moment
        and str(claims.get("serviceurl") or claims.get("serviceUrl") or "").rstrip("/")
        == str(activity.get("serviceUrl") or "").rstrip("/")
    )


def _access_token() -> str:
    now = time.time()
    with _lock:
        if _token["value"] and _token["expires"] - 300 > now:
            return _token["value"]
    app_id = os.environ.get(APP_ID_ENV, "")
    password = os.environ.get(APP_PASSWORD_ENV, "")
    if not app_id or not password:
        raise TeamsError(f"{APP_ID_ENV} and {APP_PASSWORD_ENV} must both be set")
    tenant = os.environ.get(TENANT_ENV) or "botframework.com"
    try:
        answer = entra._http_json(
            f"{entra.LOGIN_HOST}/{urllib.parse.quote(tenant)}/oauth2/v2.0/token",
            data={
                "grant_type": "client_credentials",
                "client_id": app_id,
                "client_secret": password,
                "scope": SCOPE,
            },
        )
    except entra.EntraUnavailable as exc:
        raise TeamsError(f"Bot Framework sign-in failed: {exc}") from exc
    with _lock:
        _token.update(
            value=str(answer.get("access_token") or ""),
            expires=now + float(answer.get("expires_in") or 3600),
        )
        return _token["value"]


def _send(method: str, url: str, payload: dict[str, Any], timeout: float = 15.0) -> dict:
    """The single network hop; tests monkeypatch this."""

    if not url.startswith("https://"):
        raise TeamsError("the conversation's service address is not https")
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method=method,
        headers={
            "Authorization": f"Bearer {_access_token()}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            text = response.read().decode("utf-8")
            return json.loads(text) if text else {}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise TeamsError(f"Teams could not be reached: {exc}") from exc


def _conversation_url(service_url: str, conversation: str, activity: str | None = None) -> str:
    quoted = urllib.parse.quote(conversation, safe="")
    url = f"{service_url.rstrip('/')}/v3/conversations/{quoted}/activities"
    return f"{url}/{urllib.parse.quote(activity, safe='')}" if activity else url


def _message(text: str) -> dict[str, Any]:
    return {"type": "message", "text": text, "textFormat": "markdown"}


def clean(text: str) -> str:
    """A message's words with the bot's @mention and markup removed."""

    text = _TAG.sub("", _AT.sub("", text or ""))
    return text.replace("&nbsp;", " ").replace("&lt;", "<").replace("&gt;", ">").strip()


class Outlet:
    """Where one Teams conversation's replies go."""

    platform = "teams"

    def __init__(self, service_url: str, conversation: str, reply_to: str) -> None:
        self.service_url = service_url
        self.conversation = conversation
        self.reply_to = reply_to

    def post(self, text: str) -> str:
        answer = _send(
            "POST",
            _conversation_url(self.service_url, self.conversation, self.reply_to),
            {**_message(text), "replyToId": self.reply_to},
        )
        return str(answer.get("id") or "")

    def update(self, handle: str, text: str) -> None:
        if not handle:
            self.post(text)
            return
        _send("PUT", _conversation_url(self.service_url, self.conversation, handle), _message(text))

    def private(self, text: str) -> None:
        # Only called in a personal chat, where the conversation is the person's own.
        self.post(text)


def direct_message(service_url: str, conversation: str, text: str) -> None:
    """A notice in a personal chat the person has had with the bot."""

    _send("POST", _conversation_url(service_url, conversation), _message(text))


def incoming(activity: dict[str, Any]) -> dict[str, Any] | None:
    """The parts of a message activity pheasant answers, or ``None`` to ignore it."""

    if activity.get("type") != "message":
        return None
    sender = activity.get("from") or {}
    conversation = activity.get("conversation") or {}
    data = activity.get("channelData") or {}
    user = str(sender.get("aadObjectId") or sender.get("id") or "")
    if not user or sender.get("role") == "bot":
        return None
    kind = str(conversation.get("conversationType") or "")
    tenant = str(conversation.get("tenantId") or (data.get("tenant") or {}).get("id") or "teams")
    conversation_id = str(conversation.get("id") or "")
    channel = str((data.get("channel") or {}).get("id") or conversation_id.split(";")[0])
    return {
        "team": tenant,
        "channel": channel,
        "user": user,
        "user_name": str(sender.get("name") or user),
        "text": clean(str(activity.get("text") or "")),
        "thread": conversation_id,
        "direct": kind == "personal",
        "service_url": str(activity.get("serviceUrl") or ""),
        "conversation": conversation_id,
        "activity": str(activity.get("id") or ""),
    }
