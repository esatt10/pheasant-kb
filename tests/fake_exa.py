from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

FIXTURES = Path(__file__).parent / "fixtures" / "exa"


def load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


class FakeExa:
    def __init__(self, **routes: Any) -> None:
        self.requests: list[dict[str, Any]] = []
        self.routes: dict[str, Any] = {
            "search": "search_auto.json",
            "contents": {"results": [], "statuses": []},
            "websets.list": "websets_list.json",
            "websets.get": "webset_company.json",
            "websets.items": "items_page1.json",
            "websets.items.next": "items_page2.json",
        }
        self.routes.update(routes)
        self.statuses: dict[str, list[tuple[int, dict[str, str], bytes]]] = {}

    def fail(
        self,
        route: str,
        status: int,
        headers: dict[str, str] | None = None,
        times: int = 1,
        body: bytes = b"",
    ):
        self.statuses.setdefault(route, []).extend([(status, dict(headers or {}), body)] * times)
        return self

    def route(self, method: str, url: str) -> str:
        parts = urlsplit(url)
        segments = [s for s in parts.path.split("/") if s]
        if method == "POST" and segments[-1:] == ["search"]:
            return "search"
        if method == "POST" and segments[-1:] == ["contents"]:
            return "contents"
        if segments[-1:] == ["websets"]:
            return "websets.list"
        if segments[-1:] == ["items"]:
            return "websets.items.next" if parse_qs(parts.query).get("cursor") else "websets.items"
        return "websets.get"

    def __call__(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
    ) -> tuple[int, dict[str, str], bytes]:
        name = self.route(method, url)
        self.requests.append(
            {
                "method": method,
                "url": url,
                "route": name,
                "headers": dict(headers),
                "body": json.loads(body) if body else None,
                "timeout": timeout,
            }
        )
        queued = self.statuses.get(name)
        if queued:
            return queued.pop(0)
        answer = self.routes[name]
        if callable(answer):
            answer = answer(self.requests[-1]["body"])
        payload = load(answer) if isinstance(answer, str) else answer
        return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode()
