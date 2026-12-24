from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

GATEWAY = os.environ.get("PHEASANT_GATEWAY_URL", "http://gateway:8080").rstrip("/")
TOKEN_FILE = Path(os.environ.get("PHEASANT_API_TOKEN_FILE", "/run/pheasant/secrets/api-token"))
WAIT_SECONDS = float(os.environ.get("PHEASANT_PUBLIC_CHECK_WAIT", "120"))
MINIMUM_TOKEN_LENGTH = 32
PUBLIC_HOST = "pheasant.example.ts.net"
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "public-check", "version": "1"},
    },
}


def status(path: str, token: str = "", body: dict[str, object] | None = None) -> int:
    headers = {
        "Host": PUBLIC_HOST,
        "X-Forwarded-For": "203.0.113.7",
        "Accept": "application/json, text/event-stream",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers |= {"Content-Type": "application/json", "Origin": f"https://{PUBLIC_HOST}"}
    request = urllib.request.Request(GATEWAY + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return int(response.status)
    except urllib.error.HTTPError as error:
        return int(error.code)
    except OSError:
        return 0


def wait_until_ready() -> bool:
    deadline = time.monotonic() + WAIT_SECONDS
    while status("/health") != 200:
        if time.monotonic() > deadline:
            return False
        time.sleep(2)
    return True


def problems(token: str) -> list[str]:
    found: list[str] = []
    if len(token) < MINIMUM_TOKEN_LENGTH:
        found.append(f"PHEASANT_API_TOKEN is shorter than {MINIMUM_TOKEN_LENGTH} characters")
    if not wait_until_ready():
        return [*found, "the api does not answer through the gateway"]
    expectations = (
        ("a request with no key", status("/knowledge-bases"), 401),
        ("a request with a wrong key", status("/knowledge-bases", "wrong" * 10), 401),
        ("an MCP call with no key", status("/mcp/", body=INITIALIZE), 401),
        ("/metrics", status("/metrics", token), 404),
        ("/internal/", status("/internal/graph/health", token), 404),
        ("a request with the key", status("/knowledge-bases", token), 200),
        ("an MCP call with the key", status("/mcp/", token, INITIALIZE), 200),
    )
    found += [
        f"{name} answered {answered or 'nothing'}, expected {expected}"
        for name, answered, expected in expectations
        if answered != expected
    ]
    return found


def main() -> int:
    found = problems(TOKEN_FILE.read_text(encoding="utf-8").strip())
    for problem in found:
        print(f"pheasant-kb: public address check failed: {problem}", file=sys.stderr)
    if not found:
        print("pheasant-kb: the gateway refuses callers without the key and serves those with it.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
