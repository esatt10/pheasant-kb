from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import ssl
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from pheasant.security.url_policy import UrlPolicyError, _is_public

MAX_BYTES = 2_000_000


@dataclass(frozen=True)
class Reply:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


def resolve(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise UrlPolicyError(f"{host} does not resolve") from exc
    found = list(dict.fromkeys(str(info[4][0]).split("%", 1)[0] for info in infos))
    if not found:
        raise UrlPolicyError(f"{host} does not resolve")
    return found


def public_target(url: str) -> tuple[str, int, str, str]:
    try:
        parts = urlsplit(str(url or ""))
        port = parts.port or 443
    except ValueError as exc:
        raise UrlPolicyError("the address is not a URL") from exc
    if parts.scheme != "https":
        raise UrlPolicyError("the address must be an https URL")
    if parts.username or parts.password or parts.fragment:
        raise UrlPolicyError("the address carries no sign-in and no fragment")
    host = parts.hostname or ""
    if not host:
        raise UrlPolicyError("the address has no host")
    addresses = resolve(host, port)
    if any(not _is_public(ipaddress.ip_address(address)) for address in addresses):
        raise UrlPolicyError(f"{host} is not a public address")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return host, port, path, addresses[0]


class _Pinned(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, address: str, timeout: float) -> None:
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._address = address
        self._tls = ssl.create_default_context()

    def connect(self) -> None:
        raw = socket.create_connection((self._address, self.port), self.timeout)
        try:
            self.sock = self._tls.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def post(url: str, body: bytes, headers: dict[str, str], timeout: float) -> Reply:
    host, port, path, address = public_target(url)
    connection = _Pinned(host, port, address, timeout)
    try:
        connection.request("POST", path, body=body, headers=headers)
        answer = connection.getresponse()
        return Reply(
            answer.status,
            {key.lower(): value for key, value in answer.getheaders()},
            answer.read(MAX_BYTES),
        )
    finally:
        connection.close()
