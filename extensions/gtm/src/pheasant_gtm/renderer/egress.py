"""The renderer's only way out: a CONNECT proxy that admits public TLS hosts.

The browser is launched with this proxy for every scheme and with loopback
removed from its bypass list, so each connection a page makes -- navigation,
script, XHR, WebSocket -- arrives here first. A tunnel is admitted when its
port is 443 and every address its host resolves to is public; the proxy then
connects to one of *those* addresses itself, so a name that resolves publicly
when checked and privately a moment later (DNS rebinding) cannot reach an
internal service through the browser's own lookup. Plain HTTP is refused: an
absolute-form request on a kept-alive proxy connection can name a different
host on every request, and relaying it faithfully is more parser than this
module should be. A page that needs it renders without it.

Each render gets a budget of connections and bytes (``reset``), so a page that
streams forever or opens sockets in a loop is cut off rather than billed.
"""

from __future__ import annotations

import ipaddress
import select
import socket
import socketserver
import threading
from collections.abc import Callable

from pheasant.security.url_policy import _addresses, _is_public

Address = ipaddress.IPv4Address | ipaddress.IPv6Address

MAX_CONNECTIONS = 96
MAX_BYTES = 48_000_000
CONNECT_SECONDS = 8
IDLE_SECONDS = 20
_HEADER_LIMIT = 8192


class Refused(Exception):
    """A destination the renderer may not reach."""


def admit(
    authority: str, resolve: Callable[[str], list[Address]] = _addresses
) -> tuple[str, int, list[Address]]:
    """``host:port`` -> the host, port and public addresses to connect to."""
    host, sep, port_text = authority.rpartition(":")
    if not sep or not port_text.isdigit():
        raise Refused("tunnel target needs host:port")
    port = int(port_text)
    if port != 443:
        raise Refused(f"port {port} is not admitted; the renderer reaches https only")
    host = host.strip("[]").rstrip(".").lower()
    if not host:
        raise Refused("tunnel target has no host")
    addresses = resolve(host)
    if not addresses:
        raise Refused(f"{host} does not resolve")
    private = [str(a) for a in addresses if not _is_public(a)]
    if private:
        raise Refused(f"{host} resolves to a non-public address")
    return host, port, addresses


class Budget:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.connections = 0
            self.bytes = 0
            self.refused: list[str] = []

    def open(self) -> bool:
        with self._lock:
            if self.connections >= MAX_CONNECTIONS:
                return False
            self.connections += 1
            return True

    def spend(self, count: int) -> bool:
        with self._lock:
            self.bytes += count
            return self.bytes <= MAX_BYTES

    def note_refusal(self, reason: str) -> None:
        with self._lock:
            if len(self.refused) < 20:
                self.refused.append(reason)


class _Tunnel(socketserver.BaseRequestHandler):
    server: EgressProxy

    def handle(self) -> None:
        client = self.request
        client.settimeout(CONNECT_SECONDS)
        try:
            head = _read_head(client)
        except (OSError, ValueError):
            return
        line = head.split(b"\r\n", 1)[0].decode("latin-1")
        parts = line.split()
        if len(parts) != 3 or parts[0] != "CONNECT":
            # Closed without an answer: a plain-HTTP request's response would be
            # handed to the page's script, and a page should not be able to
            # tell "refused here" from "no network".
            self.server.budget.note_refusal("only CONNECT tunnels to https hosts are admitted")
            return
        if not self.server.budget.open():
            self._refuse(client, 429, "connection budget for this render is spent")
            return
        try:
            _host, port, addresses = admit(parts[1], self.server.resolve)
        except Refused as exc:
            self._refuse(client, 403, str(exc))
            return
        upstream = None
        for address in addresses:
            try:
                upstream = self.server.connect((str(address), port), CONNECT_SECONDS)
                break
            except OSError:
                continue
        if upstream is None:
            self._refuse(client, 502, "could not connect")
            return
        with upstream:
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            _relay(client, upstream, self.server.budget)

    def _refuse(self, client: socket.socket, status: int, reason: str) -> None:
        self.server.budget.note_refusal(reason)
        message = reason.encode("utf-8", "replace")
        try:
            client.sendall(
                f"HTTP/1.1 {status} Refused\r\nContent-Length: {len(message)}\r\n"
                "Connection: close\r\n\r\n".encode("ascii")
                + message
            )
        except OSError:
            pass


def _read_head(client: socket.socket) -> bytes:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = client.recv(1024)
        if not chunk:
            raise ValueError("connection closed before the request head")
        data += chunk
        if len(data) > _HEADER_LIMIT:
            raise ValueError("request head too large")
    return data


def _relay(left: socket.socket, right: socket.socket, budget: Budget) -> None:
    left.settimeout(None)
    right.settimeout(None)
    peers = {left: right, right: left}
    while True:
        readable, _, _ = select.select(list(peers), [], [], IDLE_SECONDS)
        if not readable:
            return
        for source in readable:
            try:
                data = source.recv(65536)
            except OSError:
                return
            if not data or not budget.spend(len(data)):
                return
            try:
                peers[source].sendall(data)
            except OSError:
                return


class EgressProxy(socketserver.ThreadingTCPServer):
    """Listens on loopback; ``budget`` is reset by the renderer per page."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        *,
        resolve: Callable[[str], list[Address]] = _addresses,
        connect: Callable[[tuple[str, int], float], socket.socket] = socket.create_connection,
    ) -> None:
        super().__init__(("127.0.0.1", 0), _Tunnel)
        self.resolve = resolve
        self.connect = connect
        self.budget = Budget()

    @property
    def address(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> EgressProxy:
        threading.Thread(target=self.serve_forever, name="gtm-egress", daemon=True).start()
        return self
