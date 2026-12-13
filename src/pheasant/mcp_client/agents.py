"""MCP client configs for coding agents (Product Framework Step 30.5).

Claude Code (project ``.mcp.json``) and Cursor (``.cursor/mcp.json``) share
one config shape — ``{"mcpServers": {name: {command, args}}}`` — so a single
builder serves both; only the destination file differs. Three attach modes:

- ``local``: the pip-installed ``pheasant`` binary speaks MCP over stdio —
  the zero-docker path that pairs with ``pheasant up``.
- ``docker-exec`` / ``docker-run``: reuse the proven VS Code arg vectors
  (``vscode.py``) for containerized regions.
"""

from __future__ import annotations

import json
from typing import Any

from pheasant.mcp_client.vscode import docker_exec_stdio_config, docker_run_stdio_config

AGENT_CONFIG_FILES = {
    "claude-code": ".mcp.json",
    "cursor": ".cursor/mcp.json",
}


def local_stdio_server(config_path: str = "pheasant.yaml") -> dict[str, Any]:
    """The inner server entry for a locally installed pheasant."""
    return {
        "command": "pheasant",
        "args": ["mcp", "--config", config_path, "--transport", "stdio"],
    }


def with_profile(
    server: dict[str, Any],
    profile: str | None,
    knowledge_base: str | None = None,
    workspace: str | None = None,
) -> dict[str, Any]:
    """Serve a profile's tools only (``pheasant mcp --profile``); None is every tool.

    ``knowledge_base`` serves one knowledge base, ``workspace`` every one the
    caller can see (``""``) or a selection (``"a,b"``), as ``/k/<kb>/mcp`` and
    ``/mcp/workspace`` do. Every attach mode ends its argument vector with
    ``pheasant mcp``'s own arguments, so the flags go last in each.
    """
    if profile:
        server["args"] = [*server["args"], "--profile", profile]
    if knowledge_base:
        server["args"] = [*server["args"], "--knowledge-base", knowledge_base]
    elif workspace is not None:
        server["args"] = [*server["args"], "--workspace", *([workspace] if workspace else [])]
    return server


def agent_mcp_config(
    mode: str = "local",
    *,
    server_name: str = "pheasant",
    config_path: str = "pheasant.yaml",
    container_name: str = "pheasant",
    image: str | None = None,
    profile: str | None = None,
    knowledge_base: str | None = None,
    workspace: str | None = None,
) -> dict[str, Any]:
    """Build the ``mcpServers`` document for a coding agent.

    ``mode`` is ``local`` (pip-installed binary), ``docker-exec`` (attach to
    a running container), or ``docker-run`` (start one per session).
    ``profile`` (``agent``, an extension id) serves that subset of the tools,
    and ``knowledge_base`` / ``workspace`` the knowledge bases (:func:`with_profile`).
    """
    if mode == "local":
        server = local_stdio_server(config_path)
    elif mode == "docker-exec":
        server = docker_exec_stdio_config(server_name, container_name)["servers"][server_name]
    elif mode == "docker-run":
        server = docker_run_stdio_config(server_name, image)["servers"][server_name]
    else:
        raise ValueError(f"unknown mode: {mode!r} (expected local|docker-exec|docker-run)")
    server.pop("type", None)  # Claude Code/Cursor infer stdio from `command`
    return {"mcpServers": {server_name: with_profile(server, profile, knowledge_base, workspace)}}


def render_agent_mcp_json(config: dict[str, Any]) -> str:
    """Render a stable, human-editable agent MCP JSON file."""
    return json.dumps(config, indent=2, sort_keys=False) + "\n"
