from __future__ import annotations

import json
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from pheasant.config.schema import PheasantConfig
from pheasant.deployment.roles import POLICIES, Role, RoleConfigurationError, validate_role
from pheasant.mcp_server.tools import PheasantTools
from pheasant.security import destinations
from tests.conftest import REPO_ROOT

COMPOSE = REPO_ROOT / "deploy" / "compose"


@pytest.fixture(autouse=True)
def _lowered(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in ("OTEL_EXPORTER_OTLP_ENDPOINT", "PHEASANT_WEB_SEARCH_URL"):
        monkeypatch.delenv(name, raising=False)
    destinations.WALL.refused.clear()
    yield
    destinations.WALL.allow = None


def _shipped(name: str) -> dict[str, Any]:
    return yaml.safe_load((COMPOSE / name).read_text(encoding="utf-8"))


def test_the_profile_is_its_answer_file_regenerated(capsys: pytest.CaptureFixture[str]) -> None:
    from pheasant.setup_wizard import Wizard

    answers = json.loads((COMPOSE / "answers" / "self-hosted.json").read_text(encoding="utf-8"))
    wizard = Wizard(accept_defaults=True, preset=answers)
    wizard.run()
    capsys.readouterr()
    assert wizard.config_dict() == _shipped("self-hosted.yaml")


def test_the_profile_calls_nothing_outside_and_the_flagship_does() -> None:
    own = PheasantConfig.model_validate(_shipped("self-hosted.yaml"))
    assert destinations.unexpected(own) == []
    assert own.security.outbound.mode == "listed"
    assert {d.capability for d in destinations.inventory(own)} >= {"answers", "embeddings"}
    flagship = PheasantConfig.model_validate(_shipped("pheasant-kb.yaml"))
    assert {d.capability for d in destinations.unexpected(flagship)} == {
        "answers",
        "judgements",
        "dictation",
        "embeddings",
        "image captions",
        "transcription",
    }


def test_a_region_that_would_call_outside_does_not_start() -> None:
    data = _shipped("self-hosted.yaml")
    data["search"]["embeddings"]["base_url"] = "https://api.openai.com/v1"
    config = PheasantConfig.model_validate(data)
    with pytest.raises(RoleConfigurationError, match="embeddings calls api.openai.com"):
        validate_role(POLICIES[Role.ALL], config)
    data["security"]["outbound"]["allow"] = ["api.openai.com"]
    validate_role(POLICIES[Role.ALL], PheasantConfig.model_validate(data))


def test_the_command_fails_on_an_unexpected_destination(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from pheasant.cli import main

    assert main(["egress", "-c", str(COMPOSE / "self-hosted.yaml")]) == 0
    assert main(["egress", "-c", str(COMPOSE / "pheasant-kb.yaml")]) == 1
    assert "UNEXPECTED answers [gpt-6-luna]: api.openai.com" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("host", "local"),
    [
        ("postgres", True),
        ("models.corp.internal", True),
        ("10.2.3.4", True),
        ("::1", True),
        ("api.openai.com", False),
        ("8.8.8.8", False),
    ],
)
def test_what_counts_as_inside(host: str, local: bool) -> None:
    assert destinations.is_local(host) is local


def test_the_wall_stops_a_call_nobody_configured() -> None:
    config = PheasantConfig.model_validate(_shipped("self-hosted.yaml"))
    assert destinations.enforce(config) is True
    for address in (("api.openai.com", 443), ("8.8.8.8", 53)):
        with pytest.raises(destinations.UnexpectedDestination, match="security.outbound.allow"):
            socket.create_connection(address, timeout=2)
    with pytest.raises(destinations.UnexpectedDestination):
        destinations.guard("https://github.com/owner/repo.git")
    assert destinations.WALL.refused == ["api.openai.com", "8.8.8.8", "github.com"]
    config.security.outbound.mode = "open"
    assert destinations.enforce(config) is False
    destinations.guard("https://github.com/owner/repo.git")


class _Model:
    def __init__(self) -> None:
        self.calls: list[str] = []
        model = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                model.calls.append(self.path)
                if self.path.endswith("/embeddings"):
                    texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
                    answer: dict[str, Any] = {
                        "data": [
                            {"index": n, "embedding": [1.0, float(len(text) % 7), 0.5, 0.25]}
                            for n, text in enumerate(texts)
                        ],
                        "usage": {"prompt_tokens": 3, "total_tokens": 3},
                    }
                else:
                    message = {
                        "role": "assistant",
                        "content": "The gateway rotates credentials nightly [1].",
                    }
                    answer = {
                        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 9, "completion_tokens": 9},
                    }
                payload = json.dumps(answer).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: object) -> None:
                return None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.address = f"http://127.0.0.1:{self.server.server_port}/v1"

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def test_it_answers_from_a_local_model_and_says_so_when_that_model_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PHEASANT_LOCAL_MODEL_KEY", "local")
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, "a hosted key that must never be used")
    pytest.importorskip("lancedb")
    folder = tmp_path / "ws"
    folder.mkdir()
    (folder / "guide.md").write_text("# Gateway\n\nThe gateway rotates credentials nightly.\n")
    model = _Model()
    shipped = _shipped("self-hosted.yaml")
    embeddings = {
        **shipped["search"]["embeddings"],
        "base_url": model.address,
        "dimensions": 4,
        "max_retries": 0,
    }
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "own",
                "defaults": "standalone",
                "workspace_root": str(folder),
                "state_path": str(tmp_path / "state"),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "security": {"outbound": shipped["security"]["outbound"]},
            "search": {"embeddings": embeddings},
            "assistant": {
                "provider": "openai",
                "model": shipped["assistant"]["model"],
                "base_url": model.address,
                "api_key_env": shipped["assistant"]["api_key_env"],
                "decisions": shipped["assistant"]["decisions"],
                "voice": shipped["assistant"]["voice"],
                "web": shipped["assistant"]["web"],
            },
            "sources": [{"name": "docs", "type": "markdown_folder", "path": str(folder)}],
        }
    )
    validate_role(POLICIES[Role.ALL], config)
    tools = PheasantTools(config)
    try:
        tools.engine.sync_source("docs", "full")
        answered = tools.ask_knowledge_base("own", "When does the gateway rotate credentials?")
        assert "nightly" in answered["answer"] and answered["citations"]
        assert {path.rsplit("/", 1)[-1] for path in model.calls} == {"completions", "embeddings"}

        model.stop()
        degraded = tools.ask_knowledge_base("own", "Which credentials does the gateway rotate?")
        assert degraded["citations"]
        assert "could not be reached" in degraded["answer"] and "nightly" in degraded["answer"]
        assert destinations.WALL.refused == []
    finally:
        tools.engine.close()
