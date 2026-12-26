from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.security.identity import Identity
from pheasant.services import kb_scope, live_sources
from pheasant.services import knowledge_bases as kb_service

CONFIGURED = "a2akb"
SHARED, MEMBERS, PRIVATE, UNPUBLISHED = "kb-shared", "kb-members", "kb-vault", "kb-drafts"
PEOPLE = {
    "ana": ("ana@example.com", "Admin"),
    "dana": ("dana@example.com", "Contributor"),
    "bo": ("bo@example.com", "Reader"),
    "cy": ("cy@example.com", "Reader"),
}
CORPUS = {
    CONFIGURED: {
        "deploy.md": "# Deployment\n\nThe gateway rotates credentials nightly at two.\n",
        "search.md": "# Search\n\nHybrid retrieval fuses three arms by reciprocal rank.\n",
    },
    SHARED: {
        "launch.md": "# Launch\n\nThe zeppelin launch window opens on the ninth of March.\n",
        "crew.md": "# Crew\n\nThe zeppelin crew rehearses the mooring drill twice a day.\n",
    },
    MEMBERS: {
        "budget.md": "# Budget\n\nThe marmalade budget for the orchard is forty thousand crowns.\n",
    },
    PRIVATE: {
        "vault.md": "# Vault\n\nThe obsidian vault combination is kept by the night porter.\n",
    },
    UNPUBLISHED: {
        "draft.md": "# Draft\n\nThe periwinkle merger is planned for the autumn quarter.\n",
    },
}


def build(root: Path, monkeypatch: Any = None, **server: Any) -> dict[str, Any]:
    workspace = root / "workspace"
    for kb, files in CORPUS.items():
        for name, text in files.items():
            path = workspace / kb / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": CONFIGURED,
                "state_path": str(root / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(root / "exports"),
                "defaults": "standalone",
            },
            "server": {"host": "127.0.0.1", "a2a": {"tasks_per_minute": 0, **server}},
            "storage": {"graph_snapshots": False},
            "observability": {"usage": True, "interactions": {"enabled": True}},
            "security": {"api_auth": {"token_env": "A2A_TEST_TOKEN"}},
            "sources": [
                {
                    "name": "docs",
                    "type": "markdown_folder",
                    "path": str(workspace / CONFIGURED),
                    "include": ["**/*.md"],
                }
            ],
        }
    )
    if monkeypatch is not None:
        monkeypatch.setenv("A2A_TEST_TOKEN", "shared")
    tools = PheasantTools(config)
    tools.engine.sync_source("docs", "full")
    for kb in (SHARED, MEMBERS, PRIVATE, UNPUBLISHED):
        kb_service.create(tools.services, kb_service.CreateRequest(name=kb))
        tools.register_source(
            kb, "notes", "markdown_folder", path=str(workspace / kb), include=["**/*.md"]
        )
        tools.engine.sync_source(f"{kb}~notes", "full")
    tools.state.execute(
        "UPDATE knowledge_base_lifecycle SET visibility='members', owner=? WHERE kb_id=?",
        (PEOPLE["dana"][0], MEMBERS),
    )
    tools.state.execute(
        "UPDATE knowledge_base_lifecycle SET visibility='private', owner=? WHERE kb_id=?",
        (PEOPLE["dana"][0], PRIVATE),
    )
    kb_scope.invalidate()
    live_sources.invalidate()
    app = create_app(config, config_path=root / "pheasant.yaml")
    identities = {
        token: Identity(principal=who, method="personal_key", roles=(role,))
        for token, (who, role) in PEOPLE.items()
    }
    app.state.identity.authenticate = lambda supplied: identities.get(str(supplied))
    client = TestClient(app)
    return {
        "config": config,
        "tools": tools,
        "app": app,
        "client": client,
        "services": tools.services,
        "state": tools.state,
        "root": root,
    }


def auth(who: str, version: str | None = "1.0", **headers: str) -> dict[str, str]:
    found = {"Authorization": f"Bearer {who}", **headers}
    if version:
        found["A2A-Version"] = version
    return found


def message(text: str, **fields: Any) -> dict[str, Any]:
    return {
        "messageId": str(uuid.uuid4()),
        "role": "ROLE_USER",
        "parts": [{"text": text}],
        **fields,
    }


def rpc(
    region: dict[str, Any],
    agent: str,
    method: str,
    params: dict[str, Any],
    *,
    who: str = "ana",
    version: str | None = "1.0",
) -> dict[str, Any]:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    answer = region["client"].post(f"/a2a/{agent}", json=body, headers=auth(who, version))
    assert answer.status_code == 200, answer.text
    return answer.json()


def ask(region: dict[str, Any], agent: str, text: str, **kwargs: Any) -> dict[str, Any]:
    fields = kwargs.pop("message", {})
    params = {"message": message(text, **fields), **kwargs.pop("params", {})}
    return rpc(region, agent, "SendMessage", params, **kwargs)


def frames(text: str) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]


def wait_for(check: Any, seconds: float = 20.0) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(0.05)
    raise AssertionError("it did not happen in time")
