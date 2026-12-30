from __future__ import annotations

import importlib.util
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from pheasant.config.schema import PheasantConfig
from pheasant.deployment.roles import resolve_role, validate_role

REPO_ROOT = Path(__file__).resolve().parents[1]


def _documents(path: Path) -> list[dict[str, Any]]:
    return [doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc]


COMPOSE_FLEET = REPO_ROOT / "deploy" / "compose" / "docker-compose.scale.yml"
COMPOSE_CONFIG = REPO_ROOT / "deploy" / "compose"


def test_compose_manifests_live_under_the_deployment_directory() -> None:
    assert not list(REPO_ROOT.glob("docker-compose*.yml"))
    assert {path.name for path in COMPOSE_CONFIG.glob("docker-compose*.yml")} == {
        "docker-compose.gtm.yml",
        "docker-compose.gtm-render.yml",
        "docker-compose.media.yml",
        "docker-compose.public.yml",
        "docker-compose.scale.yml",
        "docker-compose.self-hosted.yml",
        "docker-compose.web-search.yml",
    }


def test_the_gtm_renderer_holds_only_its_token_on_a_network_of_its_own() -> None:
    overlay = yaml.safe_load(
        (COMPOSE_CONFIG / "docker-compose.gtm-render.yml").read_text(encoding="utf-8")
    )
    renderer = overlay["services"]["gtm-renderer"]
    assert renderer["networks"] == ["gtm-render"]
    assert renderer["volumes"] == ["gtm-renderer-secret:/run/pheasant-gtm-renderer:ro"]
    assert set(renderer["environment"]) == {"PHEASANT_GTM_RENDERER_TOKEN_FILE"}
    assert renderer["read_only"] and renderer["cap_drop"] == ["ALL"]
    for tier in ("api", "indexer"):
        assert overlay["services"][tier]["networks"] == ["default", "gtm-render"]
        assert overlay["services"][tier]["environment"]["PHEASANT_GTM_RENDERER_URL"] == (
            "http://gtm-renderer:8780"
        )


def test_the_web_search_overlay_runs_searxng_beside_the_api_and_nothing_more() -> None:
    overlay = yaml.safe_load(
        (COMPOSE_CONFIG / "docker-compose.web-search.yml").read_text(encoding="utf-8")
    )
    services = overlay["services"]
    assert set(services) == {"searxng", "api", "indexer"}
    assert set(services["indexer"]) == {"environment"}
    searxng = services["searxng"]
    assert "@sha256:" in searxng["image"]
    assert searxng["cap_drop"] == ["ALL"]
    assert set(searxng["environment"]) == {"SEARXNG_SECRET", "SEARXNG_BASE_URL"}
    for tier in ("api", "indexer"):
        assert services[tier]["environment"]["PHEASANT_WEB_SEARCH_URL"].endswith(
            "http://searxng:8080}"
        )
    settings = yaml.safe_load(
        (COMPOSE_CONFIG / "searxng" / "settings.yml").read_text(encoding="utf-8")
    )
    assert "json" in settings["search"]["formats"]


PUBLIC = COMPOSE_CONFIG / "public"
PUBLIC_KEY = "k" * 64


def _public_overlay() -> dict[str, Any]:
    text = (COMPOSE_CONFIG / "docker-compose.public.yml").read_text(encoding="utf-8")
    return dict(yaml.safe_load(text)["services"])


def test_the_public_overlay_reaches_the_api_only_through_the_gateway() -> None:
    services = _public_overlay()
    assert set(services) == {"api", "secrets-init", "gateway", "public-check", "tailscale"}
    assert services["api"] == {"networks": ["default", "gateway"]}
    assert services["gateway"]["networks"] == ["gateway", "public"]
    assert services["public-check"]["networks"] == ["public"]
    assert services["tailscale"]["networks"] == ["public"]
    assert services["tailscale"]["depends_on"] == {
        "public-check": {"condition": "service_completed_successfully"}
    }
    assert services["secrets-init"]["environment"]["PHEASANT_API_TOKEN"].startswith(
        "${PHEASANT_API_TOKEN:?"
    )
    for name in ("gateway", "public-check", "tailscale"):
        assert "ports" not in services[name]
        assert services[name]["cap_drop"] == ["ALL"]
        assert services[name]["security_opt"] == ["no-new-privileges:true"]
    for name in ("gateway", "tailscale"):
        assert "@sha256:" in services[name]["image"]
        assert not [mount for mount in services[name]["volumes"] if "secrets" in mount]


def test_the_public_address_serves_the_gateway_over_https_alone() -> None:
    serve = yaml.safe_load((PUBLIC / "tailscale" / "serve.json").read_text(encoding="utf-8"))
    assert serve["TCP"] == {"443": {"HTTPS": True}}
    [(site, handlers)] = serve["Web"].items()
    assert handlers == {"Handlers": {"/": {"Proxy": "http://gateway:8080"}}}
    assert serve["AllowFunnel"] == {site: True}


def test_the_gateway_hides_internal_paths_and_marks_every_request_as_forwarded() -> None:
    conf = (PUBLIC / "gateway.conf").read_text(encoding="utf-8")
    for refused in ("location = /metrics", "location = /internal", "location ^~ /internal/"):
        assert f"{refused} {{ return 404; }}" in conf
    for line in (
        "proxy_set_header Host localhost:8765;",
        "proxy_set_header X-Forwarded-For $remote_addr;",
        "proxy_set_header X-Forwarded-Host $host;",
        "proxy_set_header X-Forwarded-Proto https;",
        "proxy_buffering off;",
        "limit_req zone=callers",
    ):
        assert line in conf


@pytest.fixture
def public_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    spec = importlib.util.spec_from_file_location("public_check", PUBLIC / "check.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    answers: dict[str, int] = {"/health": 200, "/metrics": 404, "/internal/graph/health": 404}

    class Region(BaseHTTPRequestHandler):
        def answer(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            keyed = self.headers.get("Authorization") == f"Bearer {PUBLIC_KEY}"
            self.send_response(answers.get(self.path, 200 if keyed else 401))
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = answer
        do_POST = answer

        def log_message(self, format: str, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Region)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(module, "GATEWAY", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(module, "TOKEN_FILE", tmp_path / "api-token")
    monkeypatch.setattr(module, "WAIT_SECONDS", 0.0)
    module.TOKEN_FILE.write_text(PUBLIC_KEY + "\n", encoding="utf-8")
    module.answers = answers
    yield module
    server.shutdown()
    server.server_close()


def test_the_public_check_passes_a_region_that_enforces_its_key(public_check: ModuleType) -> None:
    assert public_check.main() == 0


@pytest.mark.parametrize(
    ("path", "answered", "named"),
    [
        ("/knowledge-bases", 200, "a request with no key answered 200"),
        ("/mcp/", 200, "an MCP call with no key answered 200"),
        ("/mcp/", 421, "an MCP call with the key answered 421"),
        ("/metrics", 200, "/metrics answered 200"),
        ("/health", 502, "the api does not answer"),
    ],
)
def test_the_public_check_refuses_a_region_that_does_not(
    public_check: ModuleType,
    capsys: pytest.CaptureFixture[str],
    path: str,
    answered: int,
    named: str,
) -> None:
    public_check.answers[path] = answered
    assert public_check.main() == 1
    assert named in capsys.readouterr().err


def test_the_public_check_refuses_a_short_key_and_never_prints_it(
    public_check: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    public_check.TOKEN_FILE.write_text("hunter2\n", encoding="utf-8")
    assert public_check.main() == 1
    err = capsys.readouterr().err
    assert "shorter than 32 characters" in err
    assert "hunter2" not in err


def test_the_compose_fleet_has_the_high_throughput_topology() -> None:
    compose = yaml.safe_load(COMPOSE_FLEET.read_text(encoding="utf-8"))
    services = compose["services"]
    assert set(services) == {
        "postgres",
        "nats",
        "db-init",
        "workspace-init",
        "api",
        "graph",
        "indexer",
        "logger",
        "worker",
    }
    assert services["logger"]["profiles"] == ["observability"]
    assert all("profiles" not in services[name] for name in set(services) - {"logger"})

    roles = {}
    for name in ("api", "graph", "indexer"):
        command = services[name]["command"]
        assert command[:2] == ["serve", "--role"]
        roles[name] = command[2]
    assert roles == {"api": "api", "graph": "graph", "indexer": "indexer"}

    worker_command = services["worker"]["command"]
    assert worker_command[:3] == ["worker", "--transport", "grpc"]
    assert "--max-workers" in worker_command
    assert "scale" not in services["indexer"]

    assert services["db-init"]["restart"] == "no"
    for name in ("api", "graph", "indexer"):
        assert services[name]["depends_on"]["db-init"] == {
            "condition": "service_completed_successfully"
        }
        assert services[name]["depends_on"]["workspace-init"] == {
            "condition": "service_completed_successfully"
        }


def test_the_compose_fleet_starts_from_an_isolated_workspace_volume() -> None:
    compose = yaml.safe_load(COMPOSE_FLEET.read_text(encoding="utf-8"))

    assert "pheasant-workspace" in compose["volumes"]
    assert (
        "${PHEASANT_FLEET_WORKSPACE_PATH:-pheasant-workspace}:/workspace:ro"
        in compose["services"]["api"]["volumes"]
    )
    assert (
        "${PHEASANT_FLEET_WORKSPACE_PATH:-pheasant-workspace}:/workspace"
        in compose["services"]["indexer"]["volumes"]
    )
    initializer = compose["services"]["workspace-init"]
    assert initializer["user"] == "0:0"
    init_command = initializer["command"]
    assert len(init_command) == 1
    assert "mkdir -p /workspace/sources" in init_command[0]
    assert "chown 10001:10001 /workspace /workspace/sources" in init_command[0]
    assert initializer["volumes"] == [
        "${PHEASANT_FLEET_WORKSPACE_PATH:-pheasant-workspace}:/workspace"
    ]


def test_the_compose_worker_gets_no_database_url() -> None:
    compose = yaml.safe_load(COMPOSE_FLEET.read_text(encoding="utf-8"))
    env = compose["services"]["worker"]["environment"]
    assert "PHEASANT_DATABASE_URL" not in env
    assert "PHEASANT_INDEX_WORKER_TOKEN" in env


def _compose_env(path: Path, service: str) -> dict[str, str]:
    import re

    compose = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw = compose["services"][service].get("environment") or {}
    resolved: dict[str, str] = {}
    for key, value in raw.items():
        text = str(value)
        for reference, default in re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(:[?-][^}]*)?\}", text):
            substitute = default[2:] if default.startswith(":-") else f"unset-{reference}"
            text = re.sub(r"\$\{" + reference + r"(:[?-][^}]*)?\}", substitute, text)
        resolved[key] = text
    return resolved


def test_the_compose_fleet_gives_each_boundary_its_own_secret() -> None:
    fleet_env = _compose_env(COMPOSE_FLEET, "api")
    worker_env = _compose_env(COMPOSE_FLEET, "worker")

    for required in (
        "PHEASANT_API_TOKEN",
        "PHEASANT_GRAPH_SERVICE_TOKEN",
        "PHEASANT_INGESTION_SERVICE_TOKEN",
    ):
        assert required in fleet_env
        assert fleet_env[required].startswith("unset-"), f"{required} has a default"
    assert fleet_env["PHEASANT_GRAPH_SERVICE_TOKEN"] != fleet_env["PHEASANT_INDEX_WORKER_TOKEN"]
    assert fleet_env["PHEASANT_INGESTION_SERVICE_TOKEN"] != fleet_env["PHEASANT_INDEX_WORKER_TOKEN"]
    assert (
        fleet_env["PHEASANT_INGESTION_SERVICE_TOKEN"] != fleet_env["PHEASANT_GRAPH_SERVICE_TOKEN"]
    )

    assert set(worker_env) == {"PHEASANT_CONFIG", "PHEASANT_INDEX_WORKER_TOKEN"}


def test_the_compose_configs_are_valid_for_their_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    fleet = PheasantConfig.model_validate(
        yaml.safe_load((COMPOSE_CONFIG / "fleet.yaml").read_text(encoding="utf-8"))
    )
    worker = PheasantConfig.model_validate(
        yaml.safe_load((COMPOSE_CONFIG / "worker.yaml").read_text(encoding="utf-8"))
    )

    for role in ("api", "graph", "indexer"):
        with monkeypatch.context() as patched:
            for key, value in _compose_env(COMPOSE_FLEET, role).items():
                patched.setenv(key, value)
            validate_role(resolve_role(fleet, role), fleet)
    with monkeypatch.context() as patched:
        for key in ("PHEASANT_DATABASE_URL", "PHEASANT_API_TOKEN", "OPENAI_API_KEY"):
            patched.delenv(key, raising=False)
        for key, value in _compose_env(COMPOSE_FLEET, "worker").items():
            patched.setenv(key, value)
        validate_role(resolve_role(worker, "worker"), worker)

    assert fleet.security.acl_enforced is True
    assert fleet.security.api_auth.token_env == "PHEASANT_API_TOKEN"
    assert worker.server.api.enabled is False

    assert fleet.sync.queue.enabled is True
    assert fleet.sync.queue.backend == "nats"
    assert fleet.sync.queue.nats_servers == ["nats://nats:4222"]
    assert fleet.storage.backend == "postgres"
    assert fleet.sync.concurrency.remote_worker_urls == ["grpc://worker:8766"]
    assert fleet.sync.concurrency.worker_transport == "grpc"
    assert worker.sync.concurrency.remote_worker_enabled is True
    assert fleet.server.api.drain_seconds > 0
    assert fleet.graph.query_service_url == "http://graph:8765"
    assert fleet.graph.query_service_token_env == "PHEASANT_GRAPH_SERVICE_TOKEN"


CI_COMPOSE = REPO_ROOT / "deploy" / "compose" / "ci" / "docker-compose.log-tier.yml"
CI_CONFIG = REPO_ROOT / "deploy" / "compose" / "ci" / "pheasant.log-tier.yaml"


def test_the_log_tier_topology_splits_producing_from_draining(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compose = yaml.safe_load(CI_COMPOSE.read_text(encoding="utf-8"))
    services = compose["services"]
    assert set(services) == {"postgres", "nats", "db-init", "api", "logger"}
    assert services["api"]["command"] == ["serve", "--role", "api"]
    assert services["logger"]["command"] == ["serve", "--role", "logger"]

    config = PheasantConfig.model_validate(yaml.safe_load(CI_CONFIG.read_text(encoding="utf-8")))
    env = _compose_env(CI_COMPOSE, "api")
    assert env.get("PHEASANT_API_TOKEN")
    for role in ("api", "logger"):
        with monkeypatch.context() as patched:
            patched.setenv("PHEASANT_API_TOKEN", env["PHEASANT_API_TOKEN"])
            validate_role(resolve_role(config, role), config)

    from pheasant.cli import _owns_log_upkeep

    assert _owns_log_upkeep(config, resolve_role(config, "api")) is False
    assert _owns_log_upkeep(config, resolve_role(config, "logger")) is False


def test_the_ci_topology_exercises_the_whole_ledger_path() -> None:
    config = PheasantConfig.model_validate(yaml.safe_load(CI_CONFIG.read_text(encoding="utf-8")))
    interactions = config.observability.interactions

    assert interactions.enabled
    assert interactions.queue.enabled
    assert interactions.cold_enabled
    assert config.memory.formation.enabled
    assert config.storage.backend == "postgres"


COMPOSE = REPO_ROOT / "deploy" / "compose"


def _fleet_configs() -> dict[str, Any]:
    import json

    return {
        "compose fleet.yaml": PheasantConfig.model_validate(
            yaml.safe_load((COMPOSE / "fleet.yaml").read_text(encoding="utf-8"))
        ),
        **{
            f"answers/{name}.json": json.loads((COMPOSE / "answers" / f"{name}.json").read_text())
            for name in ("scalable", "pheasant-kb")
        },
    }


def _probe_source(config: PheasantConfig) -> Any:
    probe = PheasantConfig.model_validate(
        {"sources": [{"name": "probe", "type": "document_folder", "path": "/tmp"}]}
    ).sources[0]
    return config.effective_source(probe)


@pytest.mark.parametrize("name", ["compose fleet.yaml"])
def test_every_fleet_chunks_by_plan_and_reads_long_pdfs_on_its_workers(name: str) -> None:
    from pheasant.ingestion.chunk_plan import strategy_of
    from pheasant.sync.pdf_split import remote_pdf_pages

    config = _fleet_configs()[name]
    assert strategy_of(_probe_source(config)) == "auto"
    reader = remote_pdf_pages(config)
    assert reader is not None and reader.pages_per_task == 500
    assert reader.transport == config.sync.concurrency.worker_transport


@pytest.mark.parametrize("name", ["answers/scalable.json", "answers/pheasant-kb.json"])
def test_the_fleet_answer_files_regenerate_the_same_defaults(name: str) -> None:
    answers = _fleet_configs()[name]
    assert answers["sync.source_processing.chunk_strategy"] == "auto"
    assert answers["sync.concurrency.remote_worker_pdf_pages_per_task"] == 500


def _wizard_config(name: str) -> dict[str, Any]:
    import json

    from pheasant.setup_wizard import Wizard

    answers = json.loads((COMPOSE / "answers" / f"{name}.json").read_text(encoding="utf-8"))
    wizard = Wizard(accept_defaults=True, preset=answers)
    wizard.run()
    return wizard.config_dict()


def test_the_lab_fleet_admits_what_pheasant_swarm_search_needs() -> None:
    from pheasant.mcp_server.server import _transport_security

    config = PheasantConfig.model_validate(_wizard_config("pheasant-kb"))
    assert "api:8765" in _transport_security(config).allowed_hosts
    assert config.pheasant.name == "pheasant-kb"
    assert Path("/state") in config.security.allow_workspace_roots
    assert config.readiness.enabled
    assert config.security.api_auth.token_env == "PHEASANT_API_TOKEN"
    assert not any(source.name == "agent-memory" for source in config.sources)
