"""What an MCP client reads from the server, held equal to a stored snapshot.

Tool, resource and prompt descriptions are public API (CLAUDE.md rule 8). The
snapshot holds `tools/list` for every profile (name, description, input schema,
annotations, meta), resources, resource templates and prompts.

Regenerate after an intended change:
    PHEASANT_UPDATE_SNAPSHOT=1 pytest tests/test_mcp_surface_snapshot.py
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from unittest import mock

import pytest

pytest.importorskip("mcp")

from pheasant import extensions  # noqa: E402
from pheasant.config.schema import PheasantConfig  # noqa: E402
from pheasant.mcp_server import profiles, server  # noqa: E402

SNAPSHOT = Path(__file__).parent / "fixtures" / "mcp_surface.json"
REGENERATE = "PHEASANT_UPDATE_SNAPSHOT=1 pytest tests/test_mcp_surface_snapshot.py"


class _Facade:
    def __getattr__(self, name):
        return mock.MagicMock()


def _dump(items) -> list:
    return [json.loads(item.model_dump_json(by_alias=True, exclude_none=True)) for item in items]


def surface(monkeypatch) -> dict:
    monkeypatch.setenv("PHEASANT_FLUID_PILOT", "1")
    monkeypatch.setenv("PHEASANT_TABLES_PILOT", "1")
    monkeypatch.setattr(server, "create_mcp_tools", lambda config, vector=None: _Facade())
    mcp = server.create_mcp_server(PheasantConfig())

    async def run() -> dict:
        result: dict = {}
        for name in ("all", *sorted(mcp.pheasant_profiles)):
            with profiles.serving(None if name == "all" else name):
                tools = await mcp.list_tools()
            result[name] = {"tools": {t.name: _dump([t])[0] for t in tools}}
        result["resources"] = _dump(await mcp.list_resources())
        result["templates"] = _dump(await mcp.list_resource_templates())
        result["prompts"] = _dump(await mcp.list_prompts())
        return result

    return asyncio.run(run())


def _differences(old, new, path="") -> list[str]:
    if type(old) is not type(new):
        return [f"{path}: {str(old)[:80]!r} -> {str(new)[:80]!r}"]
    if isinstance(old, dict):
        out: list[str] = []
        for key in sorted(set(old) | set(new)):
            if key not in old or key not in new:
                out.append(f"{path}/{key}: {'added' if key not in old else 'removed'}")
            else:
                out += _differences(old[key], new[key], f"{path}/{key}")
        return out
    if isinstance(old, list):
        if len(old) != len(new):
            return [f"{path}: {len(old)} items -> {len(new)}"]
        return [
            d
            for i, (a, b) in enumerate(zip(old, new, strict=True))
            for d in _differences(a, b, f"{path}[{i}]")
        ]
    return [] if old == new else [f"{path}: {str(old)[:80]!r} -> {str(new)[:80]!r}"]


def test_the_mcp_surface_matches_its_snapshot(monkeypatch):
    if not any(e.id == "gtm" for e in extensions.installed_extensions()):
        pytest.skip("the snapshot includes the gtm extension")
    current = surface(monkeypatch)
    if os.environ.get("PHEASANT_UPDATE_SNAPSHOT") == "1":
        SNAPSHOT.write_bytes((json.dumps(current, indent=1, sort_keys=True) + "\n").encode())
        pytest.skip("snapshot regenerated")
    stored = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    differences = _differences(stored, json.loads(json.dumps(current)))
    assert not differences, (
        "the MCP surface changed (descriptions are public API). If intended, regenerate with "
        f"`{REGENERATE}`. First differences:\n" + "\n".join(differences[:15])
    )
