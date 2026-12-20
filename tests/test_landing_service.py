from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.ingestion.landing_service import (
    LandingServiceClient,
    LandingServiceError,
    LocalLandingZone,
    RemoteLandingZone,
    landing_zone_for_config,
)
from tests.conftest import make_nats_queue_settings

TOKEN = "landing-token-for-tests"


def test_no_configured_url_keeps_the_local_write(loaded_config: Any) -> None:
    assert loaded_config.ingestion.landing_service_url is None
    assert isinstance(landing_zone_for_config(loaded_config), LocalLandingZone)


def test_a_configured_url_forwards(loaded_config: Any) -> None:
    loaded_config.ingestion.landing_service_url = "http://indexer:8765"
    assert isinstance(landing_zone_for_config(loaded_config), RemoteLandingZone)


def test_the_writing_tier_never_forwards_to_itself(loaded_config: Any) -> None:
    loaded_config.ingestion.landing_service_url = "http://indexer:8765"
    zone = landing_zone_for_config(loaded_config, force_local=True)
    assert isinstance(zone, LocalLandingZone)


def test_an_oversized_file_is_refused_before_it_crosses_the_network() -> None:
    class Explode:
        def land(self, *_args: Any, **_kwargs: Any) -> dict:
            raise AssertionError("the bytes must not leave this process")

    zone = RemoteLandingZone(Explode())  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="over the"):
        zone.write("uploads", "big.md", b"x" * 2048, unique=True, max_bytes=1024)
    with pytest.raises(ValueError, match="empty"):
        zone.write("uploads", "empty.md", b"", unique=True, max_bytes=None)


class _Server:
    def __init__(self, app: Any) -> None:
        import uvicorn

        self.config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error")
        self.server = uvicorn.Server(self.config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> str:
        self.thread.start()
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if self.server.started and self.server.servers:
                sockets = self.server.servers[0].sockets
                if sockets:
                    return f"http://127.0.0.1:{sockets[0].getsockname()[1]}"
            time.sleep(0.02)
        raise RuntimeError("the landing service did not start")

    def __exit__(self, *_exc: Any) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=30)


@pytest.fixture()
def writing_tier(loaded_config: Any, config_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("PHEASANT_INGESTION_SERVICE_TOKEN", TOKEN)
    loaded_config.ingestion.landing_service_token_env = "PHEASANT_INGESTION_SERVICE_TOKEN"
    app = create_app(config=loaded_config, config_path=config_path)
    with _Server(app) as base_url:
        yield base_url


CLIENT_TOKEN_ENV = "PHEASANT_TEST_LANDING_CLIENT_TOKEN"


@pytest.fixture(autouse=True)
def _clean_client_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(CLIENT_TOKEN_ENV, raising=False)


def _client(base_url: str, token: str = TOKEN) -> LandingServiceClient:
    import os

    os.environ[CLIENT_TOKEN_ENV] = token
    return LandingServiceClient(base_url, CLIENT_TOKEN_ENV, timeout_seconds=30.0)


def test_a_forwarded_upload_is_written_by_the_far_side(writing_tier: str, state_path: Path) -> None:
    zone = RemoteLandingZone(_client(writing_tier))
    placement = zone.write("uploads", "notes.md", b"# Notes\n\nProse.\n", unique=True)

    landed = Path(placement.stored.path)
    assert landed.read_bytes() == b"# Notes\n\nProse.\n"
    assert Path(placement.directory) == state_path / "uploads" / "uploads"
    assert landed.parent == Path(placement.directory)


def test_a_pooled_knowledge_base_source_lands_too(writing_tier: str, state_path: Path) -> None:
    zone = RemoteLandingZone(_client(writing_tier))
    placement = zone.write("kb-dev~submissions", "a.md", b"# A\n\nProse.\n", unique=True)

    assert Path(placement.stored.path).read_bytes() == b"# A\n\nProse.\n"
    assert Path(placement.directory).parent == state_path / "uploads"
    assert zone.directory("kb-dev~submissions") == placement.directory


def test_the_far_side_de_duplicates_names_when_asked(writing_tier: str) -> None:
    zone = RemoteLandingZone(_client(writing_tier))
    first = zone.write("uploads", "notes.md", b"one", unique=True)
    second = zone.write("uploads", "notes.md", b"two", unique=True)

    assert first.stored.path != second.stored.path
    assert Path(first.stored.path).read_bytes() == b"one"
    assert Path(second.stored.path).read_bytes() == b"two"

    third = zone.write("uploads", "fixed.md", b"first", unique=False)
    fourth = zone.write("uploads", "fixed.md", b"second", unique=False)
    assert third.stored.path == fourth.stored.path
    assert Path(fourth.stored.path).read_bytes() == b"second"


def test_the_landing_endpoint_is_its_own_trust_boundary(writing_tier: str) -> None:
    with pytest.raises(LandingServiceError):
        RemoteLandingZone(_client(writing_tier, token="not-the-token")).write(
            "uploads", "x.md", b"x", unique=True
        )


@pytest.mark.parametrize(
    "hostile",
    [
        "../../etc/passwd",
        "..\\..\\windows\\system32\\evil.dll",
        "/absolute/escape.md",
        "nested/../../../../out.md",
    ],
)
def test_a_hostile_relative_path_cannot_escape_the_source_directory(
    writing_tier: str, hostile: str
) -> None:
    zone = RemoteLandingZone(_client(writing_tier))
    placement = zone.write("uploads", hostile, b"payload", unique=False)

    landed = Path(placement.stored.path).resolve()
    assert landed.is_relative_to(Path(placement.directory).resolve())
    assert landed.read_bytes() == b"payload"


def test_a_source_name_cannot_escape_either(writing_tier: str, state_path: Path) -> None:
    zone = RemoteLandingZone(_client(writing_tier))
    placement = zone.write("../../escape", "x.md", b"x", unique=True)
    assert Path(placement.directory).resolve().is_relative_to((state_path / "uploads").resolve())


def test_resolving_a_directory_writes_nothing(writing_tier: str, state_path: Path) -> None:
    zone = RemoteLandingZone(_client(writing_tier))
    directory = Path(zone.directory("brand-new"))
    assert directory == state_path / "uploads" / "brand-new"
    assert list(directory.iterdir()) == []


def test_the_far_side_enforces_the_size_limit_itself(writing_tier: str, loaded_config: Any) -> None:
    loaded_config.sync.limits.max_file_size_mb = 1
    limit_mb = loaded_config.sync.limits.max_file_size_mb
    oversized = b"x" * ((limit_mb * 1024 * 1024) + 1024)

    with pytest.raises(LandingServiceError, match="per-file limit"):
        _client(writing_tier).land("uploads", "huge.md", oversized, unique=False)
    with pytest.raises(LandingServiceError, match="empty"):
        _client(writing_tier).land("uploads", "empty.md", b"", unique=False)


def test_the_service_layer_forwards_too_not_just_the_drop_zone(loaded_config: Any) -> None:
    from pheasant.services import ServiceContext

    loaded_config.ingestion.landing_service_url = "http://indexer:8765"
    context = ServiceContext(config=loaded_config, state=None, searcher=None)
    assert isinstance(context.landing_zone(), RemoteLandingZone)

    local = LocalLandingZone(loaded_config.pheasant.state_path)
    assert (
        ServiceContext(
            config=loaded_config, state=None, searcher=None, landing=local
        ).landing_zone()
        is local
    )


def test_an_unreachable_landing_service_is_not_a_silent_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(CLIENT_TOKEN_ENV, TOKEN)
    zone = RemoteLandingZone(LandingServiceClient("http://127.0.0.1:1", CLIENT_TOKEN_ENV, 2.0, 0))
    with pytest.raises(LandingServiceError):
        zone.write("uploads", "x.md", b"x", unique=True)


def test_the_drop_zone_forwards_end_to_end(
    writing_tier: str,
    loaded_config: Any,
    config_path: Path,
    state_path: Path,
    tmp_path: Path,
) -> None:
    import copy
    import io

    serving = copy.deepcopy(loaded_config)
    serving.pheasant.state_path = tmp_path / "api-state"
    serving.ingestion.landing_service_url = writing_tier
    serving.ingestion.landing_service_token_env = "PHEASANT_INGESTION_SERVICE_TOKEN"
    for key, value in make_nats_queue_settings().items():
        setattr(serving.sync.queue, key, value)
    serving.security.api_auth.behind_authenticating_proxy = True
    client = TestClient(create_app(config=serving, config_path=config_path, role="api"))

    response = client.post(
        "/sources/upload",
        files=[("files", ("dropped.md", io.BytesIO(b"# Dropped\n\nProse.\n"), "text/markdown"))],
        data={"source_name": "uploads", "sync_now": "false", "wait": "true"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["filename"] for item in body["stored"]] == ["dropped.md"]

    landed = state_path / "uploads" / "uploads" / "dropped.md"
    assert landed.read_bytes() == b"# Dropped\n\nProse.\n"
    assert not (tmp_path / "api-state" / "uploads" / "uploads" / "dropped.md").exists()
    assert body["path"] == str(state_path / "uploads" / "uploads")
