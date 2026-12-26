from __future__ import annotations

import json
import logging
import random
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from pheasant.a2a import protocol as p
from pheasant.connections import vault
from pheasant.persistence import a2a_store as store
from pheasant.security import pinned_http
from pheasant.security.url_policy import UrlPolicyError
from pheasant.services import ServiceContext

logger = logging.getLogger(__name__)

PROVIDER = "a2a-push"
MAX_CONFIGS = 5
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="pheasant-a2a-push")


def _key(context: ServiceContext) -> vault.VaultKey:
    config = context.config
    try:
        return vault.resolve_key(
            config.security.connections, config.pheasant.state_path, create=True
        )
    except vault.VaultUnavailable as exc:
        raise p.PushNotSupported(
            "this region has no key to seal a webhook's credentials with"
        ) from exc


def _checked(url: Any) -> str:
    text = str(url or "")
    if len(text) > 2000:
        raise p.InvalidParams("url is at most 2000 characters", field="url")
    try:
        pinned_http.public_target(text)
    except UrlPolicyError as exc:
        raise p.InvalidParams(f"url is refused: {exc}", field="url") from exc
    return text


def _header_safe(value: Any, name: str) -> str:
    text = str(value or "")
    if len(text) > 4096 or any(ord(char) < 32 or ord(char) > 126 for char in text):
        raise p.InvalidParams(f"{name} is printable ASCII", field=name)
    return text


def create(
    context: ServiceContext, task_id: str, principal: str, given: dict[str, Any]
) -> dict[str, Any]:
    url = _checked(given.get("url"))
    config_id = p.identifier(given.get("id"), "id") or secrets.token_hex(8)
    auth = given.get("authentication")
    if auth is not None and not isinstance(auth, dict):
        raise p.InvalidParams("authentication is an object", field="authentication")
    scheme = _header_safe((auth or {}).get("scheme"), "authentication.scheme")
    credentials = _header_safe((auth or {}).get("credentials"), "authentication.credentials")
    token = _header_safe(given.get("token"), "token")
    held = store.pushes(context.state, task_id)
    if len(held) >= MAX_CONFIGS and config_id not in {row["config_id"] for row in held}:
        raise p.InvalidParams(f"a task has at most {MAX_CONFIGS} webhooks", field="id")
    sealed = None
    if credentials or token:
        secret = {"credentials": credentials, "token": token}
        sealed = vault.seal(_key(context), f"{task_id}:{config_id}", PROVIDER, secret)
    row = {
        "task_id": task_id,
        "config_id": config_id,
        "principal": principal,
        "url": url,
        "scheme": scheme or None,
        "sealed": sealed,
    }
    store.set_push(context.state, row)
    return shown(row)


def shown(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"id": row["config_id"], "taskId": row["task_id"], "url": row["url"]}
    if row.get("scheme"):
        out["authentication"] = {"scheme": row["scheme"]}
    return out


def listed(context: ServiceContext, task_id: str) -> list[dict[str, Any]]:
    return [shown(row) for row in store.pushes(context.state, task_id)]


def one(context: ServiceContext, task_id: str, config_id: str | None) -> dict[str, Any]:
    rows = store.pushes(context.state, task_id)
    found = next((row for row in rows if not config_id or row["config_id"] == config_id), None)
    if found is None:
        raise p.TaskNotFound("no webhook under that id", taskId=task_id)
    return shown(found)


def _headers(context: ServiceContext, row: dict[str, Any], nonce: str, seq: int) -> dict[str, str]:
    headers = {
        "Content-Type": p.REST_MEDIA,
        "A2A-Version": p.V1,
        "User-Agent": "pheasant-a2a",
        "X-A2A-Task-Nonce": nonce,
        "X-A2A-Sequence": str(seq),
    }
    if row.get("sealed"):
        held = vault.Connection(
            name=f"{row['task_id']}:{row['config_id']}",
            provider=PROVIDER,
            method="webhook",
            status="connected",
            sealed=row["sealed"],
        )
        secret = vault.unseal(_key(context), held)
        if secret.get("credentials"):
            headers["Authorization"] = f"{row.get('scheme') or 'Bearer'} {secret['credentials']}"
        if secret.get("token"):
            headers["X-A2A-Notification-Token"] = secret["token"]
    return headers


def deliver(
    context: ServiceContext, row: dict[str, Any], nonce: str, seq: int, event: dict[str, Any]
) -> bool:
    settings = context.config.server.a2a
    body = json.dumps(event, ensure_ascii=False).encode("utf-8")
    outcome = "failed"
    for attempt in range(int(settings.push_attempts)):
        if attempt:
            time.sleep(min(30.0, 2.0**attempt) * random.uniform(0.5, 1.0))
        try:
            headers = _headers(context, row, nonce, seq)
            reply = pinned_http.post(
                row["url"], body, headers, float(settings.push_timeout_seconds)
            )
        except UrlPolicyError as exc:
            outcome = f"refused: {exc}"
            break
        except Exception as exc:  # noqa: BLE001 - a webhook that cannot be reached is retried
            outcome = f"unreachable: {type(exc).__name__}"
            continue
        outcome = f"http {reply.status}"
        if 200 <= reply.status < 300:
            store.push_outcome(context.state, row["task_id"], row["config_id"], seq, outcome)
            return True
        if reply.status not in (408, 425, 429) and reply.status < 500:
            break
    store.push_outcome(context.state, row["task_id"], row["config_id"], seq, outcome)
    return False


def _deliver_all(
    context: ServiceContext, task_id: str, nonce: str, seq: int, event: dict[str, Any]
) -> None:
    try:
        for row in store.pushes(context.state, task_id):
            deliver(context, row, nonce, seq, event)
    except Exception:  # noqa: BLE001 - a delivery never fails a task
        logger.warning("could not deliver an A2A notification for %s", task_id, exc_info=True)


def notify(
    context: ServiceContext, task_id: str, nonce: str, seq: int, event: dict[str, Any]
) -> None:
    from contextvars import copy_context

    _POOL.submit(copy_context().run, _deliver_all, context, task_id, nonce, seq, event)
