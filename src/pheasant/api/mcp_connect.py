from __future__ import annotations

import json
from typing import Any

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
UNSPECIFIED_HOSTS = frozenset({"0.0.0.0", "::", "[::]", ""})


def request_origin(headers: Any, scheme: str, netloc: str) -> str:
    forwarded_proto = str(headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    forwarded_host = str(headers.get("x-forwarded-host") or "").split(",")[0].strip()
    host = forwarded_host or str(headers.get("host") or "") or netloc
    return f"{forwarded_proto or scheme}://{host}".rstrip("/")


def _hostname(origin: str) -> str:
    authority = origin.split("://", 1)[-1]
    if authority.startswith("["):
        return authority.split("]", 1)[0] + "]"
    return authority.rsplit(":", 1)[0] if authority.count(":") == 1 else authority


def base_url(config: Any, public_url: str, origin: str) -> str:
    if public_url:
        return public_url.rstrip("/")
    if origin and _hostname(origin) not in UNSPECIFIED_HOSTS:
        return origin
    host = config.server.host
    host = "127.0.0.1" if host in UNSPECIFIED_HOSTS else host
    return f"http://{host}:{config.server.port}"


def remote_configs(name: str, url: str, *, oauth: bool, token: bool) -> dict[str, str]:
    claude: dict[str, Any] = {"type": "http", "url": url}
    vscode: dict[str, Any] = {"type": "http", "url": url}
    configs: dict[str, str] = {}
    command = f"claude mcp add --transport http {name} {url}"
    if not oauth and token:
        claude["headers"] = {"Authorization": "Bearer ${PHEASANT_API_TOKEN}"}
        vscode["headers"] = {"Authorization": "Bearer ${input:pheasant-token}"}
        command += ' --header "Authorization: Bearer $PHEASANT_API_TOKEN"'
    configs["claude-code-command"] = command
    configs["claude-code"] = json.dumps({"mcpServers": {name: claude}}, indent=2)
    vscode_file: dict[str, Any] = {"servers": {name: vscode}}
    if "headers" in vscode:
        vscode_file["inputs"] = [
            {
                "type": "promptString",
                "id": "pheasant-token",
                "description": f"{name} API token or personal key",
                "password": True,
            }
        ]
    configs["vscode"] = json.dumps(vscode_file, indent=2)
    return configs


def connection_info(
    config: Any,
    identity: Any,
    *,
    origin: str,
    config_path: str,
    tools: list[dict[str, Any]],
    knowledge_base: str | None = None,
    own_tools: bool = False,
) -> dict[str, Any]:
    from pheasant.mcp_client.agents import agent_mcp_config, render_agent_mcp_json

    transports = dict(config.server.mcp.transports)
    public_url = identity.public_url("") if identity is not None else ""
    base = base_url(config, public_url, origin)
    remote = _hostname(base) not in LOOPBACK_HOSTS
    http_url = f"{base}/mcp" if transports.get("streamable_http") else None
    entra = bool(identity is not None and identity.entra_enabled)
    auth = {
        "oauth": entra and bool(public_url),
        "api_token": bool(identity is not None and identity.shared_token_enabled),
        "personal_keys": entra,
        "provider": identity.provider() if entra else None,
    }
    name = str(config.pheasant.name or "pheasant")
    if remote and http_url:
        clients = remote_configs(name, http_url, oauth=auth["oauth"], token=auth["api_token"])
    else:
        local = render_agent_mcp_json(agent_mcp_config("local", config_path=config_path))
        clients = {"claude-code": local, "cursor": local}
    from pheasant.mcp_server.front_door import ALL
    from pheasant.mcp_server.profiles import ME
    from pheasant.mcp_server.profiles import profiles as mcp_profiles

    served = {name: one for name, one in mcp_profiles().items() if own_tools or name != ME}
    return {
        "enabled": config.server.mcp.enabled,
        "transports": transports,
        "profiles": [
            {
                "name": profile.name,
                "url": f"{http_url}/{profile.name}" if http_url else None,
                "tools": len(profile.tools),
                "description": profile.description,
                "stdio_args": ["--profile", profile.name],
            }
            for profile in served.values()
        ],
        "every_tool": {
            "url": f"{http_url}/{ALL}" if http_url else None,
            "stdio_args": ["--profile", ALL],
        },
        "knowledge_base_urls": (
            {
                "knowledge_base": knowledge_base,
                "this_knowledge_base": f"{base}/k/{knowledge_base}/mcp",
                "workspace": f"{http_url}/workspace",
                "selection": f"{http_url}/workspace?kb=<knowledge base>,<knowledge base>",
                "profiles": {
                    profile: {
                        "this_knowledge_base": f"{base}/k/{knowledge_base}/mcp/{profile}",
                        "workspace": f"{http_url}/workspace/{profile}",
                    }
                    for profile in served
                },
            }
            if http_url and knowledge_base
            else None
        ),
        "stdio_scopes": {
            "this_knowledge_base": ["--knowledge-base", knowledge_base] if knowledge_base else None,
            "workspace": ["--workspace"],
            "selection": ["--workspace", "<knowledge base>,<knowledge base>"],
        },
        "mode": "remote" if remote and http_url else "local",
        "server_name": name,
        "streamable_http_url": http_url,
        "stdio_command": ["pheasant", "mcp", "--transport", "stdio"],
        "config_path": config_path,
        "auth": auth,
        "tools": tools,
        "client_configs": clients,
    }
