from __future__ import annotations

import json
import secrets
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pheasant.media.trouble import Later, NotConnected, Trouble
from pheasant.telemetry import spend_hold
from pheasant.telemetry import usage as metering

AGENT = "pheasant"
BUSY = {408, 425, 429, 500, 502, 503, 504, 529}
ONE_DAY = 86_400.0


class Refused(Trouble):
    def __init__(self, service: str, status: int, said: str) -> None:
        super().__init__(f"{service} refused it ({status}): {said}", "refused")
        self.status = status
        self.not_billed = True


class Down(Later):
    def __init__(self, service: str, why: str, seconds: float = 600.0) -> None:
        super().__init__(f"{service} is not answering ({why})", seconds, "service_down")


class DailyLimit(Later):
    def __init__(self, service: str, seconds: float) -> None:
        super().__init__(f"{service} has reached its limit for now", seconds, "daily_limit")


def _said(error: urllib.error.HTTPError) -> str:
    try:
        text = error.read(4000).decode("utf-8", "replace")
        whole = text[text.index("{") : text.rindex("}") + 1]
        data = json.loads(whole)
        found = data.get("error") or data.get("message") or data.get("detail") or data
        if isinstance(found, dict):
            found = found.get("message") or found.get("code") or json.dumps(found)
        return " ".join(str(found).split())[:300]
    except (OSError, ValueError, AttributeError):
        return str(error.reason)[:200]


def post(
    service: str,
    url: str,
    body: bytes,
    headers: dict[str, str],
    timeout: float,
    *,
    tries: int = 3,
) -> Any:
    for attempt in range(tries):
        request = urllib.request.Request(  # noqa: S310
            url, data=body, headers={"User-Agent": AGENT, **headers}, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as answer:  # noqa: S310
                return json.loads(answer.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code not in BUSY:
                raise Refused(service, exc.code, _said(exc)) from exc
            asked = str(exc.headers.get("Retry-After") or "")
            wait = float(asked) if asked.replace(".", "", 1).isdigit() else 2.0 * 3**attempt
            if attempt + 1 == tries or wait > 60:
                if exc.code == 429:
                    raise DailyLimit(service, max(wait, 900.0)) from exc
                raise Down(service, f"HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            wait = 2.0 * 3**attempt
            if attempt + 1 == tries:
                raise Down(service, str(getattr(exc, "reason", exc))[:120]) from exc
        except ValueError as exc:
            raise Down(service, "its answer was not JSON") from exc
        time.sleep(wait)
    raise Down(service, "no answer")


def form(fields: dict[str, str | list[str]], name: str, file: Path, mime: str) -> tuple[bytes, str]:
    line = f"pheasant{secrets.token_hex(12)}"
    parts: list[bytes] = []
    for key, value in fields.items():
        for one in value if isinstance(value, list) else [value]:
            head = f'--{line}\r\nContent-Disposition: form-data; name="{key}"'
            parts.append(f"{head}\r\n\r\n{one}\r\n".encode())
    parts.append(
        f'--{line}\r\nContent-Disposition: form-data; name="{name}"; filename="sound'
        f'{file.suffix}"\r\nContent-Type: {mime}\r\n\r\n'.encode()
    )
    parts += [file.read_bytes(), f"\r\n--{line}--\r\n".encode()]
    return b"".join(parts), f"multipart/form-data; boundary={line}"


@contextmanager
def bought(kind: str, model: str, micros: int) -> Iterator[None]:
    from pheasant.telemetry.spend import GUARD

    GUARD.check()
    began = time.monotonic()
    with spend_hold.hold(kind, model, max_micros=micros):
        try:
            yield
        except Trouble:
            metering.METER.priced_call(kind, model, 0, time.monotonic() - began, ok=False)
            raise
        metering.METER.priced_call(kind, model, micros, time.monotonic() - began)


def key(env: str, service: str) -> str:
    from pheasant.connections import secret

    found = secret(env)
    if not found:
        raise NotConnected(f"{service} has no key ({env})")
    return found
