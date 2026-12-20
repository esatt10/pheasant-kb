from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.search.hybrid import MAX_RESULTS_CEILING
from pheasant.security.path_policy import PathPolicyError, resolve_config_write_target
from pheasant.sync.connectors import is_fetchable_url, require_fetchable_url
from pheasant.targets import TargetError, validate_clone_url

NOTE = "# Alpha\nthe quick brown widget service runs on port 9000\n"


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    (tmp_path / "ws" / "notes").mkdir(parents=True)
    (tmp_path / "ws" / "notes" / "a.md").write_text(NOTE, encoding="utf-8")
    (tmp_path / "state").mkdir()
    (tmp_path / "pheasant.yaml").write_text("pheasant:\n  name: sec\n", encoding="utf-8")
    return tmp_path


def _build(workspace: Path, **security: object) -> tuple[PheasantConfig, TestClient]:
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "sec",
                "workspace_root": str(workspace / "ws"),
                "state_path": str(workspace / "state"),
                "exports_path": str(workspace / "exports"),
            },
            "security": security,
            "sources": [],
        }
    )
    client = TestClient(create_app(config, config_path=str(workspace / "pheasant.yaml")))
    return config, client


def _register_notes(client: TestClient, workspace: Path, name: str = "n1") -> None:
    response = client.post(
        "/sources",
        json={
            "name": name,
            "type": "document_folder",
            "path": str(workspace / "ws" / "notes"),
            "sync_now": True,
        },
    )
    assert response.status_code == 200, response.text


def test_promote_refuses_to_write_outside_allowed_roots(workspace: Path) -> None:
    _config, client = _build(workspace)
    _register_notes(client, workspace)
    victim = workspace / "pwned.yaml"

    response = client.post(
        "/sources/n1/promote",
        json={"config_path": str(victim), "write": True},
    )

    assert response.status_code == 400
    assert not victim.exists()


def test_promote_write_target_ignores_the_source_path_escape_hatch(workspace: Path) -> None:
    _config, client = _build(workspace, allow_user_selected_source_paths=True)
    _register_notes(client, workspace)
    victim = workspace / "pwned-despite-open-source-paths.yaml"

    response = client.post(
        "/sources/n1/promote",
        json={"config_path": str(victim), "write": True},
    )

    assert response.status_code == 400
    assert not victim.exists()


def test_promote_still_writes_the_servers_own_config(workspace: Path) -> None:
    _config, client = _build(workspace)
    _register_notes(client, workspace)

    response = client.post("/sources/n1/promote", json={"write": True})

    assert response.status_code == 200
    assert response.json()["wrote_config"] is True
    assert "n1" in (workspace / "pheasant.yaml").read_text(encoding="utf-8")


def test_promote_still_writes_under_an_allowed_root(workspace: Path) -> None:
    _config, client = _build(workspace)
    _register_notes(client, workspace)
    target = workspace / "ws" / "alt.yaml"

    response = client.post(
        "/sources/n1/promote",
        json={"config_path": str(target), "write": True},
    )

    assert response.status_code == 200
    assert target.exists()


def test_resolve_config_write_target_defaults_to_the_server_config(tmp_path: Path) -> None:
    server = tmp_path / "pheasant.yaml"
    server.write_text("pheasant: {}\n", encoding="utf-8")

    assert resolve_config_write_target(None, server_config_path=server) == server.resolve()
    assert resolve_config_write_target("", server_config_path=server) == server.resolve()
    with pytest.raises(PathPolicyError):
        resolve_config_write_target(tmp_path / "elsewhere.yaml", server_config_path=server)


def test_mcp_promote_refuses_a_path_outside_allowed_roots(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.mcp_server.tools import PheasantTools

    monkeypatch.setenv("PHEASANT_CONFIG", str(workspace / "pheasant.yaml"))
    config, _client = _build(workspace)
    tools = PheasantTools(config)
    tools.register_source(
        config.knowledge_base_id,
        "n1",
        "document_folder",
        str(workspace / "ws" / "notes"),
    )
    victim = workspace / "mcp-pwned.yaml"

    with pytest.raises(PathPolicyError):
        tools.promote_runtime_source_to_config(
            config.knowledge_base_id, "n1", config_path=str(victim), write=True
        )
    assert not victim.exists()


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "file:///proc/self/environ",
        "ftp://example.com/secret",
        "/etc/passwd",
    ],
)
def test_connectors_refuse_non_http_urls(url: str) -> None:
    assert not is_fetchable_url(url)
    with pytest.raises(Exception, match="refusing to fetch"):
        require_fetchable_url(url)


@pytest.mark.parametrize("url", ["http://example.com/a", "https://example.com/a"])
def test_connectors_still_fetch_http(url: str) -> None:
    assert is_fetchable_url(url)
    assert require_fetchable_url(url) == url


def test_file_url_web_collection_indexes_nothing(workspace: Path) -> None:
    secret = workspace / "secret.txt"
    secret.write_text("TOP-SECRET-API-KEY-abc123", encoding="utf-8")
    _config, client = _build(workspace)

    response = client.post(
        "/sources",
        json={
            "name": "exfil",
            "type": "web_collection",
            "path": str(workspace / "ws"),
            "urls": [f"file://{secret}"],
            "include": ["**/*"],
            "connector": {"allow_experimental": True},
            "sync_now": True,
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["sync_result"]["indexed_artifacts"] == 0

    hits = client.post("/search", json={"query": "TOP-SECRET-API-KEY-abc123"}).json()["results"]
    assert not any("TOP-SECRET" in str(hit) for hit in hits)


def test_cors_does_not_admit_arbitrary_origins(workspace: Path) -> None:
    _config, client = _build(workspace)

    response = client.get("/overview", headers={"Origin": "https://evil.example"})

    assert response.headers.get("access-control-allow-origin") not in {"*", "https://evil.example"}


def test_cors_admits_the_configured_ui_origin(workspace: Path) -> None:
    _config, client = _build(workspace)

    response = client.get("/overview", headers={"Origin": "http://localhost:5173"})

    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_cors_wildcard_remains_available_as_an_explicit_opt_in(workspace: Path) -> None:
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "sec",
                "workspace_root": str(workspace / "ws"),
                "state_path": str(workspace / "state"),
                "exports_path": str(workspace / "exports"),
            },
            "server": {"api": {"cors_allow_all_origins": True}},
            "sources": [],
        }
    )
    client = TestClient(create_app(config, config_path=str(workspace / "pheasant.yaml")))

    response = client.get("/overview", headers={"Origin": "https://anywhere.example"})

    assert response.headers.get("access-control-allow-origin") == "*"


def test_relevant_files_enforces_acls_like_search(workspace: Path) -> None:
    _config, client = _build(workspace, acl_enforced=True, default_visibility="private")
    _register_notes(client, workspace)

    anonymous = client.post("/relevant-files", json={"query": "widget service"}).json()["files"]
    identified = client.post(
        "/relevant-files", json={"query": "widget service", "principal": "user:alice"}
    ).json()["files"]

    assert anonymous == []
    assert identified, "an authorized principal must still get results"


def test_relevant_files_still_returns_files_under_a_small_limit(workspace: Path) -> None:
    notes = workspace / "ws" / "notes"
    (notes / "index.md").write_text("# Index\n[[Runbook]] covers deploys.\n", encoding="utf-8")
    (notes / "runbook.md").write_text(
        "# Runbook\nThe widget service listens on port 9000 and is deployed by CI.\n",
        encoding="utf-8",
    )
    _config, client = _build(workspace)
    _register_notes(client, workspace)

    response = client.post("/relevant-files", json={"query": "widget service", "max_results": 3})
    files = response.json()["files"]

    assert files, "a file-bearing query must return files"
    assert all(entry.get("relative_path") for entry in files)


def test_content_endpoints_enforce_acls(workspace: Path) -> None:
    _config, client = _build(workspace, acl_enforced=True, default_visibility="private")
    _register_notes(client, workspace)
    files = client.post(
        "/relevant-files", json={"query": "widget service", "principal": "user:alice"}
    ).json()["files"]
    node_id = files[0]["node_id"]

    assert client.get("/files/summary", params={"path": "a.md"}).status_code == 403
    assert client.get("/nodes/content", params={"node_id": node_id}).status_code == 403

    allowed_summary = client.get(
        "/files/summary", params={"path": "a.md", "principal": "user:alice"}
    )
    allowed_content = client.get(
        "/nodes/content", params={"node_id": node_id, "principal": "user:alice"}
    )
    assert allowed_summary.status_code == 200
    assert allowed_content.status_code == 200


def test_content_endpoints_unchanged_when_enforcement_is_off(workspace: Path) -> None:
    _config, client = _build(workspace)
    _register_notes(client, workspace)

    assert client.get("/files/summary", params={"path": "a.md"}).status_code == 200
    assert client.post("/relevant-files", json={"query": "widget service"}).json()["files"]


@pytest.mark.parametrize(
    "url",
    [
        "ext::sh -c touch% /tmp/pwned% x.git",
        "--upload-pack=touch /tmp/pwned.git",
        "-c core.pager=sh.git",
        "file:///etc/passwd.git",
        "ftp://example.com/x.git",
        "https://x-access-token:secret@github.com/me/private.git",
        "",
    ],
)
def test_clone_urls_that_are_not_clone_urls_are_refused(url: str) -> None:
    with pytest.raises(TargetError):
        validate_clone_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/me/proj",
        "https://github.com/me/proj.git",
        "http://git.internal/me/proj.git",
        "git@github.com:me/proj.git",
        "ssh://git@host/me/proj.git",
        "git://host/proj.git",
    ],
)
def test_real_clone_urls_still_pass(url: str) -> None:
    assert validate_clone_url(url) == url


def test_git_env_pins_transports_and_never_prompts() -> None:
    from pheasant.targets import _git_env

    env = _git_env()
    pairs = {
        env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"]
        for i in range(int(env["GIT_CONFIG_COUNT"]))
    }
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert pairs["protocol.allow"] == "never"
    assert pairs["protocol.https.allow"] == "always"


def _tar_with(members: list[tarfile.TarInfo], payloads: dict[str, bytes]) -> io.BytesIO:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for member in members:
            data = payloads.get(member.name)
            tar.addfile(member, io.BytesIO(data) if data is not None else None)
    buffer.seek(0)
    return buffer


def test_max_results_is_clamped(workspace: Path) -> None:
    _config, client = _build(workspace)
    _register_notes(client, workspace)

    response = client.post("/search", json={"query": "widget", "max_results": 10**9})

    assert response.status_code == 200
    assert len(response.json()["results"]) <= MAX_RESULTS_CEILING


def _authenticated(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("PHEASANT_API_TOKEN", "s3cret-token")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "sec",
                "workspace_root": str(workspace / "ws"),
                "state_path": str(workspace / "state"),
                "exports_path": str(workspace / "exports"),
            },
            "security": {"api_auth": {"token_env": "PHEASANT_API_TOKEN"}},
            "sources": [],
        }
    )
    return TestClient(create_app(config, config_path=str(workspace / "pheasant.yaml")))


def test_a_configured_token_is_required_on_the_whole_api(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _authenticated(workspace, monkeypatch)

    for method, path, payload in (
        ("post", "/search", {"query": "widget", "max_results": 3}),
        ("get", "/sources", None),
        ("post", "/sources", {"name": "x", "type": "document_folder", "path": "/tmp"}),
        ("get", "/config", None),
    ):
        response = getattr(client, method)(path, **({"json": payload} if payload else {}))
        assert response.status_code == 401, f"{method} {path} answered without a token"
        assert response.headers.get("WWW-Authenticate") == "Bearer"

    ok = client.post(
        "/search",
        json={"query": "widget", "max_results": 3},
        headers={"authorization": "Bearer s3cret-token"},
    )
    assert ok.status_code == 200


def test_a_wrong_token_is_refused(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _authenticated(workspace, monkeypatch)
    for header in ("Bearer wrong", "Basic s3cret-token", "s3cret-token", ""):
        response = client.get("/sources", headers={"authorization": header})
        assert response.status_code == 401


def test_a_non_ascii_token_is_a_401_not_a_500(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _authenticated(workspace, monkeypatch)
    response = client.get("/sources", headers={"authorization": b"Bearer s3cret-tok\xe9n"})
    assert response.status_code == 401


def test_the_probes_and_metrics_stay_open(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _authenticated(workspace, monkeypatch)
    for path in ("/health", "/ready", "/metrics"):
        assert client.get(path).status_code == 200


def test_the_ui_shell_is_public_but_its_api_routes_are_not(
    tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>ui</title>", encoding="utf-8")
    (dist / "pheasant.png").write_bytes(b"png")
    (assets / "app.js").write_text("console.log('ui')", encoding="utf-8")
    monkeypatch.setenv("PHEASANT_UI_DIST", str(dist))
    client = _authenticated(workspace, monkeypatch)

    assert client.get("/").status_code == 200
    assert client.get("/pheasant.png").status_code == 200
    assert client.get("/assets/app.js").status_code == 200
    assert client.get("/sources").status_code == 401


def test_internal_routes_keep_their_own_boundary_token(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PHEASANT_INDEX_WORKER_TOKEN", "worker-token")
    client = _authenticated(workspace, monkeypatch)

    body = {"source": {}, "item": {}, "payload": {}}
    response = client.post("/internal/indexing/prepare", json=body)
    assert response.status_code in {401, 404}
    assert "this region requires a bearer token" not in response.text


def test_no_token_configured_leaves_the_api_exactly_as_it_was(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PHEASANT_API_TOKEN", raising=False)
    _config, client = _build(workspace)
    assert client.get("/sources").status_code == 200


def test_a_process_with_the_api_off_serves_only_its_own_surface(workspace: Path) -> None:
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "sec",
                "workspace_root": str(workspace / "ws"),
                "state_path": str(workspace / "state"),
                "exports_path": str(workspace / "exports"),
            },
            "server": {"api": {"enabled": False}},
            "sources": [],
        }
    )
    client = TestClient(create_app(config, config_path=str(workspace / "pheasant.yaml")))

    for path in ("/health", "/ready", "/metrics"):
        assert client.get(path).status_code == 200
    assert client.get("/sources").status_code == 404
    assert client.post("/search", json={"query": "widget"}).status_code == 404
    prepared = client.post(
        "/internal/indexing/prepare",
        json={"source": {}, "item": {}, "payload": {}},
    )
    assert "serves no knowledge-base API" not in prepared.text
