from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pheasant.a2a import card_check, legacy, signing
from pheasant.a2a import protocol as p
from pheasant.federation.client import LiveCallFailed

CARD_PATH = "/.well-known/agent-card.json"
MAX_REPLY = 2_000_000
POLL_FIRST, POLL_MOST = 0.25, 2.0
MODES = ["text/markdown", "text/plain", "application/json"]


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_: Any, **__: Any) -> None:
        return None


_OPENER = build_opener(_NoRedirect)


@dataclass
class Reply:
    state: str
    text: str
    task_id: str | None = None
    context_id: str | None = None
    citations: list[dict[str, Any]] = field(default_factory=list)


def _refuse_link_local(url: str) -> None:
    host = urlsplit(url).hostname or ""
    try:
        found = {str(info[4][0]).split("%", 1)[0] for info in socket.getaddrinfo(host, None)}
    except (OSError, UnicodeError) as exc:
        raise LiveCallFailed(f"{host} does not resolve", outcome="unreachable") from exc
    for address in found:
        if ipaddress.ip_address(address).is_link_local:
            raise LiveCallFailed(f"{host} is a machine's own metadata address", outcome="refused")


def _http(
    url: str, *, headers: dict[str, str], timeout: float, body: Any = None
) -> tuple[int, dict[str, str], bytes]:
    _refuse_link_local(url)
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = Request(url, data=data, headers={"User-Agent": "pheasant-a2a", **headers})
    try:
        with _OPENER.open(request, timeout=max(0.1, timeout)) as answer:
            raw = answer.read(MAX_REPLY + 1)
            status, found = answer.status, dict(answer.headers.items())
    except HTTPError as exc:
        raw = exc.read(20_000)
        status, found = exc.code, dict(exc.headers.items())
    except TimeoutError as exc:
        raise LiveCallFailed(f"no answer within {timeout:g}s", outcome="timeout") from exc
    except (URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, TimeoutError):
            raise LiveCallFailed(f"no answer within {timeout:g}s", outcome="timeout") from exc
        raise LiveCallFailed(f"could not be reached ({reason})", outcome="unreachable") from exc
    if len(raw) > MAX_REPLY:
        raise LiveCallFailed("its reply is over the reading limit", outcome="refused")
    return status, found, raw


def _json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise LiveCallFailed("its reply is not JSON", outcome="error") from exc


def card_url(endpoint: str) -> str:
    if urlsplit(endpoint).path.endswith(".json"):
        return endpoint
    return endpoint.rstrip("/") + CARD_PATH


def fetch_card(endpoint: str, headers: dict[str, str], timeout: float) -> dict[str, Any]:
    url = card_url(endpoint)
    status, _, raw = _http(
        url, headers={"Accept": "application/json", "A2A-Version": p.V1, **headers}, timeout=timeout
    )
    if status != 200:
        raise LiveCallFailed(f"its card answered HTTP {status}", outcome="refused")
    card = _json(raw)
    return {
        "url": url,
        "card": card,
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def signature(card: dict[str, Any], url: str, timeout: float) -> dict[str, Any]:
    held = [item for item in card.get("signatures") or [] if isinstance(item, dict)]
    if not held:
        return {"signed": False}
    home = urlsplit(url)
    for item in held[:3]:
        try:
            header = signing.header_of(item)
            jku = str(header.get("jku") or "")
            if urlsplit(jku).netloc != home.netloc or urlsplit(jku).scheme != home.scheme:
                continue
            status, _, raw = _http(jku, headers={"Accept": "application/json"}, timeout=timeout)
            keys = _json(raw).get("keys") if status == 200 else None
        except (LiveCallFailed, ValueError, AttributeError):
            continue
        for key in keys or []:
            if isinstance(key, dict) and key.get("kid") == header.get("kid"):
                return {"signed": True, "valid": signing.verify(card, item, key)}
    return {"signed": True, "valid": None}


class Remote:
    def __init__(self, interface: dict[str, str], headers: dict[str, str]) -> None:
        self.interface = interface
        self.url = interface["url"]
        self.old = interface["version"].startswith("0.")
        self.rest = interface["binding"] == p.REST
        self.headers = {
            **headers,
            "Content-Type": p.REST_MEDIA if self.rest else "application/json",
            "Accept": "application/json, " + p.REST_MEDIA,
            "A2A-Version": p.V03 if self.old else p.V1,
        }

    def _call(self, operation: str, params: dict[str, Any], timeout: float) -> Any:
        if self.interface.get("tenant"):
            params = {**params, "tenant": self.interface["tenant"]}
        if self.rest:
            return self._rest(operation, params, timeout)
        method = operation
        if self.old:
            method = next(old for old, new in p.METHODS_03.items() if new == operation)
        body = {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": method, "params": params}
        status, _, raw = _http(self.url, headers=self.headers, timeout=timeout, body=body)
        self._signed_in(status)
        answer = _json(raw) if raw else {}
        if not isinstance(answer, dict):
            raise LiveCallFailed("its reply is not JSON-RPC")
        if answer.get("error"):
            raise self._error(answer["error"], status)
        if status >= 400 or "result" not in answer:
            raise LiveCallFailed(f"it answered HTTP {status}", outcome="refused")
        return answer["result"]

    def _rest(self, operation: str, params: dict[str, Any], timeout: float) -> Any:
        base = self.url.rstrip("/")
        if operation == p.SEND:
            path, body = "/message:send", params
        elif operation == p.CANCEL:
            path, body = f"/tasks/{quote(params['id'], safe='')}:cancel", {}
        else:
            path, body = f"/tasks/{quote(params['id'], safe='')}", None
        status, _, raw = _http(base + path, headers=self.headers, timeout=timeout, body=body)
        self._signed_in(status)
        answer = _json(raw) if raw else {}
        if status >= 400:
            raise self._error((answer or {}).get("error") or {}, status)
        return answer

    @staticmethod
    def _signed_in(status: int) -> None:
        if status in (401, 403):
            raise LiveCallFailed(
                f"it refused the sign-in (HTTP {status}); connect an account for it",
                outcome="not_connected",
            )

    @staticmethod
    def _error(error: Any, status: int) -> LiveCallFailed:
        said = error.get("message") if isinstance(error, dict) else error
        text = card_check.clean(said, 200) or f"HTTP {status}"
        limited = status == 429
        return LiveCallFailed(text, outcome="rate_limited" if limited else "refused")

    def send(
        self, text: str, timeout: float, *, task_id: str | None, context_id: str | None
    ) -> dict[str, Any]:
        message: dict[str, Any] = {"messageId": str(uuid.uuid4())}
        if self.old:
            message |= {
                "kind": "message",
                "role": "user",
                "parts": [{"kind": "text", "text": text}],
            }
            configuration = {"acceptedOutputModes": MODES, "blocking": False}
        else:
            message |= {
                "role": "ROLE_USER",
                "parts": [{"text": text, "mediaType": "text/plain"}],
            }
            configuration = {"acceptedOutputModes": MODES, "returnImmediately": True}
        if task_id:
            message["taskId"] = task_id
        if context_id:
            message["contextId"] = context_id
        params = {"message": message, "configuration": configuration}
        return self._found(self._call(p.SEND, params, timeout))

    def task(self, task_id: str, timeout: float) -> dict[str, Any]:
        return self._found({"task": self._call(p.GET_TASK, {"id": task_id}, timeout)})

    def cancel(self, task_id: str, timeout: float = 3.0) -> None:
        try:
            self._call(p.CANCEL, {"id": task_id}, timeout)
        except Exception:  # noqa: BLE001 - the caller has already moved on
            return

    def _found(self, result: Any) -> dict[str, Any]:
        if not isinstance(result, dict):
            raise LiveCallFailed("its reply holds no task")
        if self.old:
            result = result.get("task") or result.get("message") or result
            if result.get("kind") == "message" or "parts" in result:
                return {"message": legacy.message_from_03(result)}
            return {"task": legacy.task_in(result)}
        if isinstance(result.get("message"), dict) or isinstance(result.get("task"), dict):
            return result
        raise LiveCallFailed("its reply holds no task")


def _texts(parts: Any) -> tuple[list[str], list[dict[str, Any]]]:
    texts, data = [], []
    for part in parts if isinstance(parts, list) else []:
        if not isinstance(part, dict):
            continue
        if isinstance(part.get("text"), str):
            texts.append(card_check.clean(part["text"]))
        elif part.get("data") is not None:
            data.append(part["data"])
        elif isinstance(part.get("url"), str):
            texts.append(card_check.clean(part["url"], 2000))
    return texts, data


def _citation(data: Any) -> dict[str, Any] | None:
    if not isinstance(data, dict) or not data.get("title"):
        return None
    locator = data.get("locator") if isinstance(data.get("locator"), dict) else {}
    return {
        "title": card_check.clean(data["title"], 200),
        "source": card_check.clean(data.get("source"), 200),
        "where": card_check.clean(locator.get("url") or locator.get("path"), 500),
        "synced_at": card_check.clean(data.get("synced_at"), 40),
    }


def read(found: dict[str, Any]) -> Reply:
    if isinstance(found.get("message"), dict):
        texts, _ = _texts(found["message"].get("parts"))
        return Reply(
            p.COMPLETED, "\n\n".join(texts).strip(), None, found["message"].get("contextId")
        )
    task = found["task"]
    status = task.get("status") if isinstance(task.get("status"), dict) else {}
    state = str(status.get("state") or p.WORKING)
    said, _ = _texts((status.get("message") or {}).get("parts"))
    texts: list[str] = []
    citations: list[dict[str, Any]] = []
    for artifact in task.get("artifacts") or []:
        if not isinstance(artifact, dict):
            continue
        words, data = _texts(artifact.get("parts"))
        texts += words
        for item in data:
            cited = _citation(item)
            if cited:
                citations.append(cited)
            else:
                texts.append(card_check.clean(json.dumps(item, ensure_ascii=False), 4000))
    chosen = said if state != p.COMPLETED else (texts or said)
    return Reply(
        state,
        "\n\n".join(chosen).strip(),
        str(task.get("id") or "") or None,
        str(task.get("contextId") or "") or None,
        citations[:50],
    )


def ask(
    remote: Remote,
    text: str,
    timeout: float,
    *,
    task_id: str | None = None,
    context_id: str | None = None,
) -> Reply:
    deadline = time.monotonic() + timeout
    reply = read(remote.send(text, timeout, task_id=task_id, context_id=context_id))
    pause = POLL_FIRST
    while reply.state not in p.TERMINAL and reply.state not in p.INTERRUPTED:
        left = deadline - time.monotonic()
        if left <= pause or not reply.task_id:
            if reply.task_id:
                remote.cancel(reply.task_id)
            raise LiveCallFailed(f"no answer within {timeout:g}s", outcome="timeout")
        time.sleep(pause)
        pause = min(POLL_MOST, pause * 1.5)
        reply = read(remote.task(reply.task_id, deadline - time.monotonic()))
    if reply.state in (p.FAILED, p.REJECTED, p.CANCELED):
        said = reply.text[:200] or "it gave no reason"
        raise LiveCallFailed(f"it could not answer: {said}", outcome="refused")
    return reply
