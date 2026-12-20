from __future__ import annotations

import json
from typing import Any

from pheasant.mcp_client.vscode import docker_exec_stdio_config, docker_run_stdio_config

AGENT_CONFIG_FILES = {
    "claude-code": ".mcp.json",
    "cursor": ".cursor/mcp.json",
}


def local_stdio_server(config_path: str = "pheasant.yaml") -> dict[str, Any]:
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
    if mode == "local":
        server = local_stdio_server(config_path)
    elif mode == "docker-exec":
        server = docker_exec_stdio_config(server_name, container_name)["servers"][server_name]
    elif mode == "docker-run":
        server = docker_run_stdio_config(server_name, image)["servers"][server_name]
    else:
        raise ValueError(f"unknown mode: {mode!r} (expected local|docker-exec|docker-run)")
    server.pop("type", None)
    return {"mcpServers": {server_name: with_profile(server, profile, knowledge_base, workspace)}}


def render_agent_mcp_json(config: dict[str, Any]) -> str:
    return json.dumps(config, indent=2, sort_keys=False) + "\n"
