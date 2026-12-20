from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pheasant import foundry
from pheasant.services import ServiceContext
from pheasant.services.errors import VoiceNotConfigured, VoiceUnavailable

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_API_KEY_ENV = "OPENAI_API_KEY"
SAMPLE_RATE = 24000
_OPENAI_WIRE = frozenset({"openai", "azure"})
RELAY_PATH = "/assistant/voice/relay"
RELAY_TICKET_KIND = "voice_relay"
RELAY_TICKET_PROTOCOL = "pheasant-voice-ticket."


def _settings(context: ServiceContext) -> Any:
    assistant = getattr(context.config, "assistant", None)
    return getattr(assistant, "voice", None) if assistant is not None else None


def transport(settings: Any) -> str:
    chosen = str(getattr(settings, "transport", "auto") or "auto")
    if chosen != "auto":
        return chosen
    return "relay" if foundry.is_foundry_url(getattr(settings, "base_url", None)) else "direct"


def _managed_identity() -> bool:
    from pheasant.security import entra

    return entra.managed_identity_available()


def _resolve_key(
    settings: Any, credential: Any, env: dict[str, str]
) -> tuple[str | None, str | None]:
    base_url = getattr(settings, "base_url", None)
    named = getattr(settings, "api_key_env", None)
    if named:
        return env.get(str(named)) or None, base_url
    if credential is not None and getattr(credential, "provider", None) in _OPENAI_WIRE:
        return getattr(credential, "api_key", None) or None, base_url or getattr(
            credential, "base_url", None
        )
    return env.get(DEFAULT_API_KEY_ENV) or None, base_url


def _unavailable_reason(
    context: ServiceContext, credential: Any, env: dict[str, str]
) -> str | None:
    assistant = getattr(context.config, "assistant", None)
    settings = _settings(context)
    if assistant is None or not getattr(assistant, "enabled", True):
        return "the assistant is disabled"
    if settings is None or not getattr(settings, "enabled", True):
        return "assistant.voice.enabled is off"
    if transport(settings) == "relay":
        api_key, base_url = _resolve_key(settings, None, env)
        if api_key or (foundry.is_foundry_url(base_url) and _managed_identity()):
            return None
        named = getattr(settings, "api_key_env", None) or DEFAULT_API_KEY_ENV
        return (
            f"no credential reaches assistant.voice (set {named}, or run with a managed identity)"
        )
    api_key, _ = _resolve_key(settings, credential, env)
    if not api_key:
        named = getattr(settings, "api_key_env", None) or DEFAULT_API_KEY_ENV
        return f"no OpenAI key reaches assistant.voice (set {named})"
    return None


def websocket_url(base_url: str | None) -> str:
    base = foundry.openai_v1_url(base_url or DEFAULT_BASE_URL).rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://") :]
    return f"{base}/realtime?intent=transcription"


def voice_status(
    context: ServiceContext, *, credential: Any = None, env: dict[str, str]
) -> dict[str, Any]:
    settings = _settings(context)
    reason = _unavailable_reason(context, credential, env)
    return {
        "available": reason is None,
        "reason": reason,
        "model": getattr(settings, "model", None),
        "max_seconds": int(getattr(settings, "max_seconds", 60) or 60),
        "sample_rate": SAMPLE_RATE,
        "transport": transport(settings) if settings is not None else None,
    }


def session_request_body(settings: Any) -> dict[str, Any]:
    transcription: dict[str, Any] = {"model": str(settings.model)}
    if getattr(settings, "language", None):
        transcription["language"] = str(settings.language)
    transcription.update(dict(getattr(settings, "transcription", None) or {}))
    return {
        "expires_after": {"anchor": "created_at", "seconds": int(settings.secret_ttl_seconds)},
        "session": {
            "type": "transcription",
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": SAMPLE_RATE},
                    "transcription": transcription,
                }
            },
        },
    }


def start_voice_session(
    context: ServiceContext,
    *,
    credential: Any = None,
    env: dict[str, str],
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    reason = _unavailable_reason(context, credential, env)
    if reason is not None:
        raise VoiceNotConfigured(reason)
    from pheasant.services.region_controls import require_budget

    require_budget()
    settings = _settings(context)
    if transport(settings) == "relay":
        return _issue_relay_ticket(context, settings)
    api_key, base_url = _resolve_key(settings, credential, env)
    assert api_key
    base = foundry.openai_v1_url(base_url or DEFAULT_BASE_URL).rstrip("/")
    request = Request(
        f"{base}/realtime/client_secrets",
        data=json.dumps(session_request_body(settings)).encode("utf-8"),
        headers={"content-type": "application/json", **foundry.auth_headers(base, api_key)},
        method="POST",
    )
    try:
        with (opener or urlopen)(
            request, timeout=float(settings.request_timeout_seconds)
        ) as response:
            payload = json.loads(response.read().decode("utf-8") or "{}")
    except HTTPError as exc:
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8") or "{}")
            detail = str((body.get("error") or {}).get("message") or "")
        except Exception:  # noqa: BLE001 - the status is the useful half
            pass
        logger.warning("voice session refused by the provider: HTTP %s %s", exc.code, detail)
        raise VoiceUnavailable(f"HTTP {exc.code}" + (f": {detail}" if detail else "")) from exc
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        raise VoiceUnavailable(exc) from exc
    secret = payload.get("value")
    expires_at = payload.get("expires_at")
    nested = payload.get("client_secret")
    if not secret and isinstance(nested, dict):
        secret = nested.get("value")
        expires_at = expires_at or nested.get("expires_at")
    if not secret:
        raise VoiceUnavailable("the provider returned no client secret")
    return {
        "client_secret": str(secret),
        "expires_at": expires_at,
        "model": str(settings.model),
        "websocket_url": websocket_url(base_url),
        "sample_rate": SAMPLE_RATE,
        "max_seconds": int(settings.max_seconds),
        "transport": "direct",
    }


@dataclass(frozen=True)
class RelayTarget:
    url: str
    headers: dict[str, str]
    session_event: dict[str, Any]
    max_seconds: int
    principal: str | None
    model: str


def _issue_relay_ticket(context: ServiceContext, settings: Any) -> dict[str, Any]:
    from pheasant.persistence import auth_tokens
    from pheasant.security.identity import current_identity

    identity = current_identity()
    principal = getattr(identity, "principal", None) if identity is not None else None
    try:
        ticket, row = auth_tokens.issue(
            context.state,
            kind=RELAY_TICKET_KIND,
            lifetime=timedelta(seconds=int(settings.secret_ttl_seconds)),
            principal=principal,
            data={"model": str(settings.model)},
        )
    except Exception as exc:  # noqa: BLE001 - a state store that cannot take the row
        logger.warning("voice relay ticket could not be issued", exc_info=True)
        raise VoiceUnavailable(f"the relay ticket could not be issued ({exc})") from exc
    return {
        "client_secret": ticket,
        "expires_at": int(datetime.fromisoformat(row["expires_at"]).timestamp()),
        "model": str(settings.model),
        "websocket_url": RELAY_PATH,
        "sample_rate": SAMPLE_RATE,
        "max_seconds": int(settings.max_seconds),
        "transport": "relay",
    }


def open_relay(context: ServiceContext, ticket: str, *, env: dict[str, str]) -> RelayTarget | None:
    from pheasant.persistence import auth_tokens

    settings = _settings(context)
    if not ticket or settings is None or transport(settings) != "relay":
        return None
    if _unavailable_reason(context, None, env) is not None:
        return None
    record = auth_tokens.consume(context.state, ticket, kind=RELAY_TICKET_KIND)
    if record is None:
        return None
    api_key, base_url = _resolve_key(settings, None, env)
    url = websocket_url(base_url)
    if api_key:
        headers = foundry.auth_headers(url, api_key)
    else:
        headers = foundry.credential_headers(url, "")
        if not headers:
            return None
    return RelayTarget(
        url=url,
        headers=headers,
        session_event={
            "type": "session.update",
            "session": session_request_body(settings)["session"],
        },
        max_seconds=int(settings.max_seconds),
        principal=record.get("principal"),
        model=str(settings.model),
    )


def relay_ticket(offered_protocols: str) -> str:
    for protocol in (part.strip() for part in (offered_protocols or "").split(",")):
        if protocol.startswith(RELAY_TICKET_PROTOCOL):
            return protocol[len(RELAY_TICKET_PROTOCOL) :]
    return ""
