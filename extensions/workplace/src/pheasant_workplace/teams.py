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
from pheasant_workplace import cards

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


class TeamsError(RuntimeError): ...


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


def _message(
    text: str, parts: list[dict[str, Any]] | None = None, base: str = ""
) -> dict[str, Any]:
    if parts is None and cards.needs_layout(text):
        parts = [{"type": "text", "text": text}]
    if not parts:
        return {"type": "message", "text": text, "textFormat": "markdown"}
    card = {"contentType": cards.CARD_TYPE, "content": cards.teams(parts, base)}
    return {"type": "message", "summary": text[:200], "attachments": [card]}


def clean(text: str) -> str:
    text = _TAG.sub("", _AT.sub("", text or ""))
    return text.replace("&nbsp;", " ").replace("&lt;", "<").replace("&gt;", ">").strip()


class Outlet:
    platform = "teams"

    def __init__(self, service_url: str, conversation: str, reply_to: str) -> None:
        self.service_url = service_url
        self.conversation = conversation
        self.reply_to = reply_to

    def post(self, text: str, parts: list[dict[str, Any]] | None = None, base: str = "") -> str:
        answer = _send(
            "POST",
            _conversation_url(self.service_url, self.conversation, self.reply_to),
            {**_message(text, parts, base), "replyToId": self.reply_to},
        )
        return str(answer.get("id") or "")

    def update(self, handle: str, text: str) -> None:
        if not handle:
            self.post(text)
            return
        _send("PUT", _conversation_url(self.service_url, self.conversation, handle), _message(text))

    def private(self, text: str) -> None:
        self.post(text)


def direct_message(service_url: str, conversation: str, text: str) -> None:
    _send("POST", _conversation_url(service_url, conversation), _message(text))


def incoming(activity: dict[str, Any]) -> dict[str, Any] | None:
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
    value = activity.get("value")
    said = str(value.get(cards.SAY) or "") if isinstance(value, dict) else ""
    channel = str((data.get("channel") or {}).get("id") or conversation_id.split(";")[0])
    return {
        "team": tenant,
        "channel": channel,
        "user": user,
        "user_name": str(sender.get("name") or user),
        "text": said or clean(str(activity.get("text") or "")),
        "thread": conversation_id,
        "direct": kind == "personal",
        "service_url": str(activity.get("serviceUrl") or ""),
        "conversation": conversation_id,
        "activity": str(activity.get("id") or ""),
    }
