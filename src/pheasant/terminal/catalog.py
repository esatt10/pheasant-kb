from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import get_close_matches
from typing import Any

from pheasant.terminal import wire
from pheasant.terminal.wire import Failed, Region

HELD_SECONDS = 600
MINE = "me"
ALL = "all"
WORKSPACE = "/mcp/workspace"
HIDDEN = frozenset({"principal", "principal_groups"})


@dataclass(frozen=True)
class Tool:
    name: str
    says: str
    schema: dict[str, Any]
    reads: bool
    path: str

    @property
    def command(self) -> str:
        return self.name.replace("_", "-")

    @property
    def first(self) -> str:
        return self.says.strip().split("\n\n")[0].replace("\n", " ")

    @property
    def fields(self) -> dict[str, dict[str, Any]]:
        return {k: v for k, v in self.schema.get("properties", {}).items() if k not in HIDDEN}

    @property
    def needed(self) -> list[str]:
        return [one for one in self.schema.get("required", []) if one not in HIDDEN]


def endpoint(place: Region) -> str:
    if place.knowledge_base:
        return f"{wire.scoped(place.knowledge_base)}/mcp/"
    return WORKSPACE


def _rpc(
    place: Region, path: str, method: str, params: dict[str, Any], timeout: float = 600.0
) -> dict[str, Any]:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    raw = json.dumps(body).encode()
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    with wire.send(place, "POST", path, raw, headers=headers, timeout=timeout) as answer:
        text = answer.read().decode("utf-8", "replace")
    if text.lstrip().startswith(("event:", "data:")):
        text = [line[5:] for line in text.splitlines() if line.startswith("data:")][-1]
    try:
        told = json.loads(text)
    except ValueError as exc:
        raise Failed(f"{place.url} is not a pheasant address", wire.UNREACHED) from exc
    if told.get("error"):
        raise Failed(str(told["error"].get("message") or told["error"]), detail=told["error"])
    return told.get("result") or {}


def _listed(place: Region, path: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        told = _rpc(place, path, "tools/list", {"cursor": cursor} if cursor else {}, 60)
        found += told.get("tools") or []
        cursor = told.get("nextCursor")
        if not cursor:
            return found


def _whole(place: Region, path: str) -> list[dict[str, Any]]:
    if path.rstrip("/").endswith(f"/{MINE}"):
        return _listed(place, path)
    try:
        return _listed(place, f"{path.rstrip('/')}/{ALL}")
    except Failed:
        return _listed(place, path)


def _fetched(place: Region) -> list[Tool]:
    paths = list(dict.fromkeys((endpoint(place), WORKSPACE, f"/mcp/{MINE}/")))
    tools: dict[str, Tool] = {}
    for path in paths:
        try:
            listed = _whole(place, path)
        except Failed:
            if path == paths[0]:
                raise
            continue
        for one in listed:
            reads = bool((one.get("annotations") or {}).get("readOnlyHint"))
            name = str(one["name"])
            tools.setdefault(
                name,
                Tool(name, str(one.get("description") or ""), one["inputSchema"], reads, path),
            )
    return sorted(tools.values(), key=lambda tool: tool.name)


def _cache(place: Region) -> Any:
    mark = hashlib.sha256(
        "\x1f".join((place.url, place.key, place.knowledge_base)).encode()
    ).hexdigest()[:24]
    return wire.settings_folder() / "tools" / f"{mark}.json"


def tools(place: Region, fresh: bool = False) -> list[Tool]:
    path = _cache(place)
    if not fresh:
        try:
            if 0 <= time.time() - path.stat().st_mtime < HELD_SECONDS:
                return [Tool(**one) for one in json.loads(path.read_text("utf-8"))]
        except (OSError, ValueError, TypeError):
            pass
    found = _fetched(place)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(f".{time.time_ns()}")
        part.write_text(json.dumps([vars(tool) for tool in found]), "utf-8")
        part.replace(path)
    except OSError:
        pass
    return found


def find(place: Region, said: str, others: Iterable[str] = ()) -> Tool:
    name = said.replace("-", "_")
    for fresh in (False, True):
        held = tools(place, fresh)
        if match := next((one for one in held if one.name == name), None):
            return match
    near = get_close_matches(name, [*others, *(one.name for one in held)], 4, 0.55)
    more = f" Did you mean {', '.join(n.replace('_', '-') for n in near)}?" if near else ""
    raise Failed(
        f"There is no command {said} for your key.{more} See yours with: pheasant tools", wire.USAGE
    )


def matching(held: Iterable[Tool], words: Iterable[str]) -> list[Tool]:
    wanted = [word.lower() for word in words]
    return [one for one in held if all(w in f"{one.command} {one.says}".lower() for w in wanted)]


def _refusal(text: str) -> Failed:
    says = text.strip()
    if says.startswith("Error executing tool ") and ": " in says:
        says = says.split(": ", 1)[1]
    says = "\n".join(line for line in says.splitlines() if "errors.pydantic.dev" not in line)
    return Failed(says, wire.LATER if "retry" in says.lower() else wire.REFUSED)


def call(place: Region, tool: Tool, values: dict[str, Any], timeout: float) -> tuple[Any, list]:
    told = _rpc(place, tool.path, "tools/call", {"name": tool.name, "arguments": values}, timeout)
    blocks = told.get("content") or []
    texts = [str(one.get("text") or "") for one in blocks if one.get("type") == "text"]
    if told.get("isError"):
        raise _refusal("\n".join(texts))
    others = [one for one in blocks if one.get("type") != "text"]
    held = told.get("structuredContent")
    if held is not None:
        return (held["result"] if list(held) == ["result"] else held), others
    parsed = []
    for text in texts:
        try:
            parsed.append(json.loads(text))
        except ValueError:
            parsed.append(text)
    return (parsed[0] if len(parsed) == 1 else parsed), others
