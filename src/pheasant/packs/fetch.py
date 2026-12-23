from __future__ import annotations

import http.client
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from pheasant.packs.container import BLOCK
from pheasant.packs.faults import Unreachable

TIMEOUT = 60.0
Tell = Callable[[int], None]


def check_address(url: str) -> str:
    parts = urlsplit(str(url or "").strip())
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("a feed is an https address without a sign-in in it")
    return parts.geturl()


def relative(url: str, name: str) -> str:
    return urljoin(url, name)


def _connect(host: str, port: int) -> Any:
    from pheasant.security.url_policy import _addresses, _is_public

    addresses = _addresses(host)
    if not addresses or not all(_is_public(ip) for ip in addresses):
        raise Unreachable(f"{host} is not a public address")
    connection = http.client.HTTPSConnection(host, port, timeout=TIMEOUT)

    def connect(_address: Any, timeout: Any, source_address: Any = None) -> Any:
        last: OSError | None = None
        for ip in addresses:
            try:
                return socket.create_connection((str(ip), port), timeout, source_address)
            except OSError as exc:
                last = exc
        raise last or OSError(f"could not connect to {host}")

    connection._create_connection = connect  # type: ignore[attr-defined]
    return connection


def download(url: str, target: Path, limit: int, tell: Tell | None = None) -> None:
    address = urlsplit(check_address(url))
    had = target.stat().st_size if target.exists() else 0
    if had >= limit:
        had = 0
    connection = _connect(str(address.hostname), address.port or 443)
    path = (address.path or "/") + (f"?{address.query}" if address.query else "")
    headers = {"User-Agent": "Pheasant", "Accept-Encoding": "identity"}
    if had:
        headers["Range"] = f"bytes={had}-"
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        if response.status not in (200, 206):
            raise Unreachable(f"{address.hostname} answered {response.status}")
        resumed = response.status == 206 and had > 0
        size = had if resumed else 0
        with target.open("ab" if resumed else "wb") as out:
            while block := response.read(BLOCK):
                size += len(block)
                if size > limit:
                    raise Unreachable(f"{address.hostname} sent more than it said it would")
                out.write(block)
                if tell is not None:
                    tell(size)
    except (OSError, http.client.HTTPException) as exc:
        raise Unreachable(f"{address.hostname} could not be reached") from exc
    finally:
        connection.close()
