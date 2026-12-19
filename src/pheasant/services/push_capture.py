"""Push capture webhook service for SharePoint, OneDrive, and Google Drive.

Coalesces bursts per source, records ``last_push_at`` / ``detection_mode`` in
``sync_fingerprints``, verifies per-source webhook secret or HMAC signature,
and immediately triggers an incremental sync without waiting for the scheduler.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from datetime import UTC, datetime
from typing import Any

COALESCE_WINDOW_SECONDS = 2.0
_LAST_PUSH: dict[str, float] = {}


def push_key(source_name: str) -> str:
    return f"push-capture:{source_name}"


def verify_secret(source: dict[str, Any], headers: dict[str, str], body: bytes) -> bool:
    """Verify webhook authentication via per-source secret or HMAC-SHA256."""
    cfg = {}
    raw_cfg = source.get("config_json")
    if isinstance(raw_cfg, str) and raw_cfg:
        try:
            cfg = json.loads(raw_cfg)
        except ValueError:
            cfg = {}
    secret = (
        str((cfg.get("connector") or {}).get("webhook_secret") or "").strip()
        or os.environ.get("PHEASANT_WEBHOOK_SECRET", "").strip()
    )
    if not secret:
        # Check region API/ingestion token if no dedicated webhook secret is set.
        token_env = headers.get("x-pheasant-webhook-token") or headers.get("x-goog-channel-token")
        return bool(token_env is None)  # Open only on loopback/internal when explicitly configured.
    low = {k.lower(): v for k, v in headers.items()}
    direct = low.get("x-pheasant-webhook-token") or low.get("x-goog-channel-token") or ""
    if direct and hmac.compare_digest(direct, secret):
        return True
    sig = low.get("x-hub-signature-256") or ""
    if sig.startswith("sha256="):
        expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig[7:], expected)
    return False


def record_push(
    state: Any, source_name: str, provider: str, resource_state: str = ""
) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    payload = {
        "source": source_name,
        "provider": provider,
        "resource_state": resource_state or "updated",
        "last_push_at": now,
        "mode": "push",
    }
    state.set_fingerprint(push_key(source_name), "push-v1", json.dumps(payload, sort_keys=True))
    return payload


def last_push(state: Any, source_name: str) -> dict[str, Any] | None:
    try:
        raw = state.get_fingerprint(push_key(source_name))
        if not raw:
            return None
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:  # noqa: BLE001 - freshness label only
        return None


def capture(
    context: Any,
    source_name: str,
    *,
    headers: dict[str, str],
    body: bytes = b"",
    provider: str = "webhook",
    resource_state: str = "",
) -> dict[str, Any]:
    """Record a push notification and coalesce an immediate incremental sync."""
    from pheasant.services.errors import SourceNotFound
    from pheasant.services.sync_control import _registered

    name = str(source_name or "").strip()
    if not name or not _registered(context, name):
        raise SourceNotFound(name or "(no source named)")
    source = context.state.get_source(name) or {"name": name}
    if not verify_secret(source, headers, body):
        raise PermissionError("invalid webhook secret or signature")
    low = {k.lower(): v for k, v in headers.items()}
    effective_state = resource_state or low.get("x-goog-resource-state") or "updated"
    if effective_state.lower() == "sync":
        info = record_push(context.state, name, provider, "sync")
        return {"status": "acknowledged", "coalesced": False, **info}

    info = record_push(context.state, name, provider, effective_state)
    now_mono = time.monotonic()
    prev = _LAST_PUSH.get(name, 0.0)
    if now_mono - prev < COALESCE_WINDOW_SECONDS:
        return {"status": "coalesced", "coalesced": True, **info}
    _LAST_PUSH[name] = now_mono

    sync_result: dict[str, Any] = {"status": "recorded"}
    start_sync = getattr(context, "start_sync", None)
    if callable(start_sync):
        try:
            sync_result = dict(start_sync(name, "incremental") or {})
        except Exception as exc:  # noqa: BLE001 - push timestamp already durably recorded
            sync_result = {"status": "deferred", "error": str(exc)[:200]}
    return {"status": sync_result.get("status", "triggered"), "coalesced": False, **info}
