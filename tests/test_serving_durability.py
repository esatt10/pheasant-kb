from __future__ import annotations

import json
import signal
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.deployment.serving import (
    ALWAYS_ALLOWED,
    RETRY_AFTER_SECONDS,
    ConcurrencyLimiter,
    DrainState,
    install_drain_handler,
)


def _config(
    tmp_path: Path,
    *,
    state_name: str = "state",
    max_concurrent: int = 0,
    drain_seconds: int = 0,
) -> PheasantConfig:
    workspace = tmp_path / f"workspace-{state_name}"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "note.md").write_text(
        "# Note\n\nThe deployment gateway rotates credentials nightly.\n", encoding="utf-8"
    )
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "serving",
                "state_path": str(tmp_path / state_name),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / f"{state_name}-exports"),
            },
            "storage": {"graph_snapshots": False},
            "server": {
                "api": {
                    "max_concurrent_requests": max_concurrent,
                    "drain_seconds": drain_seconds,
                }
            },
            "sources": [
                {
                    "name": "docs",
                    "type": "markdown_folder",
                    "path": str(workspace),
                    "include": ["**/*.md"],
                }
            ],
        }
    )


def test_the_limiter_is_off_by_default(tmp_path: Path) -> None:
    config = _config(tmp_path)
    assert config.server.api.max_concurrent_requests == 0

    limiter = ConcurrencyLimiter(0)
    assert limiter.enabled is False
    for _ in range(1000):
        assert limiter.acquire("/search") is True
    assert limiter.shed_total == 0


def test_the_limiter_admits_up_to_its_limit_then_sheds() -> None:
    limiter = ConcurrencyLimiter(2)

    assert limiter.acquire("/search") is True
    assert limiter.acquire("/search") is True
    assert limiter.acquire("/search") is False
    assert limiter.shed_total == 1

    limiter.release("/search")
    assert limiter.acquire("/search") is True
    assert limiter.inflight == 2
    assert limiter.peak_inflight == 2


def test_probe_routes_are_never_shed() -> None:
    limiter = ConcurrencyLimiter(1)
    assert limiter.acquire("/search") is True

    for path in sorted(ALWAYS_ALLOWED):
        assert limiter.acquire(path) is True, f"{path} was shed"
    assert limiter.shed_total == 0
    assert limiter.inflight == 1


def test_release_never_counts_below_zero() -> None:
    limiter = ConcurrencyLimiter(1)
    limiter.release("/search")
    limiter.release("/search")
    assert limiter.inflight == 0
    assert limiter.acquire("/search") is True
    assert limiter.acquire("/search") is False


def test_the_limiter_is_thread_safe() -> None:
    limiter = ConcurrencyLimiter(4)
    admitted: list[bool] = []
    lock = threading.Lock()
    barrier = threading.Barrier(16)

    def worker() -> None:
        barrier.wait(timeout=10)
        ok = limiter.acquire("/search")
        with lock:
            admitted.append(ok)
        if ok:
            time.sleep(0.02)
            limiter.release("/search")

    threads = [threading.Thread(target=worker) for _ in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert sum(admitted) + limiter.shed_total == 16
    assert limiter.peak_inflight <= 4, "more requests were in flight than the limit allows"
    assert limiter.inflight == 0


def test_a_saturated_replica_answers_429_with_retry_after(tmp_path: Path) -> None:
    config = _config(tmp_path, state_name="shed", max_concurrent=1)
    app = create_app(config)
    client = TestClient(app)

    assert app.state.limiter.acquire("/sources") is True
    response = client.get("/sources")

    assert response.status_code == 429
    assert response.headers["Retry-After"] == str(RETRY_AFTER_SECONDS)
    assert "concurrency limit" in response.json()["detail"]

    app.state.limiter.release("/sources")
    assert client.get("/sources").status_code == 200


def test_probes_still_answer_on_a_saturated_replica(tmp_path: Path) -> None:
    config = _config(tmp_path, state_name="shed-probe", max_concurrent=1)
    app = create_app(config)
    client = TestClient(app)

    assert app.state.limiter.acquire("/sources") is True
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200
    assert client.get("/metrics").status_code == 200
    assert client.get("/sources").status_code == 429


def test_health_ready_metrics_are_declared_async(tmp_path: Path) -> None:
    import inspect

    from fastapi.routing import APIRoute

    config = _config(tmp_path, state_name="async-routes")
    app = create_app(config)

    endpoints = {
        route.path: route.endpoint
        for route in app.routes
        if isinstance(route, APIRoute) and route.path in {"/health", "/ready", "/metrics"}
    }
    assert endpoints.keys() == {"/health", "/ready", "/metrics"}
    for path, endpoint in endpoints.items():
        assert inspect.iscoroutinefunction(endpoint), f"{path} is not an async def route"


@pytest.mark.asyncio
async def test_health_answers_instantly_under_full_thread_pool_saturation(
    tmp_path: Path,
) -> None:
    import asyncio

    import anyio.to_thread
    from httpx import ASGITransport, AsyncClient

    config = _config(tmp_path, state_name="health-under-saturation")
    app = create_app(config)

    pool = anyio.to_thread.current_default_thread_limiter()
    original_total = pool.total_tokens
    pool_size = 4
    pool.total_tokens = pool_size

    starts = [threading.Event() for _ in range(pool_size)]
    release = threading.Event()

    def _hog(start_evt: threading.Event) -> None:
        start_evt.set()
        release.wait(timeout=10)

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            hog_tasks = [asyncio.create_task(anyio.to_thread.run_sync(_hog, evt)) for evt in starts]
            deadline = time.monotonic() + 5
            while not all(evt.is_set() for evt in starts):
                assert time.monotonic() < deadline, "hog threads never acquired all pool tokens"
                await asyncio.sleep(0.01)

            start = time.monotonic()
            response = await client.get("/health")
            elapsed = time.monotonic() - start
            assert response.status_code == 200
            assert elapsed < 1.0, f"/health took {elapsed:.2f}s under a fully saturated pool"
        release.set()
        await asyncio.gather(*hog_tasks)
    finally:
        release.set()
        pool.total_tokens = original_total


def test_an_unlimited_replica_never_sheds(tmp_path: Path) -> None:
    config = _config(tmp_path, state_name="unlimited")
    app = create_app(config)
    client = TestClient(app)

    for _ in range(20):
        assert client.get("/sources").status_code == 200
    assert app.state.limiter.shed_total == 0


def _shed_count(body: str, path: str) -> float:
    needle = f'pheasant_requests_shed_total{{path="{path}"}} '
    for line in body.splitlines():
        if line.startswith(needle):
            return float(line[len(needle) :])
    return 0.0


def test_shedding_is_reported_in_metrics(tmp_path: Path) -> None:
    config = _config(tmp_path, state_name="shed-metrics", max_concurrent=1)
    app = create_app(config)
    client = TestClient(app)
    before = _shed_count(client.get("/metrics").text, "/sources")

    app.state.limiter.acquire("/sources")
    client.get("/sources")
    app.state.limiter.release("/sources")

    body = client.get("/metrics").text
    assert _shed_count(body, "/sources") == before + 1
    assert "pheasant_requests_inflight 0" in body
    assert "pheasant_draining 0" in body


def test_metric_paths_are_collapsed_to_one_segment(tmp_path: Path) -> None:
    config = _config(tmp_path, state_name="cardinality", max_concurrent=1)
    app = create_app(config)
    client = TestClient(app)
    before = _shed_count(client.get("/metrics").text, "/sources")

    app.state.limiter.acquire("/x")
    for suffix in ("alpha", "beta", "gamma"):
        client.get(f"/sources/{suffix}/history")
    app.state.limiter.release("/x")

    body = client.get("/metrics").text
    assert _shed_count(body, "/sources") == before + 3
    assert "alpha" not in body and "beta" not in body


def test_drain_state_tracks_when_it_began() -> None:
    state = DrainState()
    assert state.draining is False
    assert state.draining_for == 0.0

    assert state.begin() is True
    assert state.draining is True
    assert state.begin() is False
    assert state.draining_for >= 0.0

    state.reset()
    assert state.draining is False


def test_ready_reports_503_while_draining_but_health_stays_green(tmp_path: Path) -> None:
    config = _config(tmp_path, state_name="draining")
    app = create_app(config)
    client = TestClient(app)
    assert client.get("/ready").status_code == 200

    app.state.drain.begin()

    ready = client.get("/ready")
    assert ready.status_code == 503
    assert ready.json()["status"] == "draining"
    assert ready.json()["draining_for_seconds"] >= 0
    assert client.get("/health").status_code == 200
    assert "pheasant_draining 1" in client.get("/metrics").text


def test_a_draining_replica_still_serves_requests(tmp_path: Path) -> None:
    config = _config(tmp_path, state_name="drain-serve")
    app = create_app(config)
    client = TestClient(app)

    app.state.drain.begin()
    assert client.get("/sources").status_code == 200


def test_the_drain_handler_waits_then_chains_to_the_previous_handler() -> None:
    state = DrainState()
    waits: list[float] = []
    chained: list[int] = []
    pending: list[Any] = []

    previous = signal.getsignal(signal.SIGUSR1)
    try:
        signal.signal(signal.SIGUSR1, lambda signum, frame: chained.append(signum))
        install_drain_handler(
            state,
            3.0,
            signals=[signal.SIGUSR1],
            defer=lambda seconds, callback: (waits.append(seconds), pending.append(callback)),
        )

        signal.raise_signal(signal.SIGUSR1)
        time.sleep(0.05)

        assert state.draining is True
        assert waits == [3.0]
        assert chained == [], "the handler chained immediately instead of after the drain"
        pending[0]()
        assert chained == [signal.SIGUSR1], "the previous handler was replaced, not wrapped"
    finally:
        signal.signal(signal.SIGUSR1, previous)


def test_the_drain_handler_returns_immediately_rather_than_sleeping() -> None:
    state = DrainState()
    chained = threading.Event()
    previous = signal.getsignal(signal.SIGUSR1)
    try:
        signal.signal(signal.SIGUSR1, lambda signum, frame: chained.set())
        install_drain_handler(state, 0.2, signals=[signal.SIGUSR1])

        started = time.monotonic()
        signal.raise_signal(signal.SIGUSR1)
        handler_returned = time.monotonic() - started

        assert handler_returned < 0.1, "the handler blocked for the drain window"
        assert state.draining is True
        assert not chained.is_set(), "shutdown was chained before the drain elapsed"
        assert chained.wait(3.0), "the deferred chain never ran"
    finally:
        signal.signal(signal.SIGUSR1, previous)


def test_a_second_signal_skips_the_wait() -> None:
    state = DrainState()
    waits: list[float] = []
    previous = signal.getsignal(signal.SIGUSR1)
    try:
        signal.signal(signal.SIGUSR1, lambda signum, frame: None)
        install_drain_handler(
            state,
            5.0,
            signals=[signal.SIGUSR1],
            defer=lambda seconds, callback: waits.append(seconds),
        )
        signal.raise_signal(signal.SIGUSR1)
        signal.raise_signal(signal.SIGUSR1)
        time.sleep(0.05)

        assert waits == [5.0], "the second signal waited again"
    finally:
        signal.signal(signal.SIGUSR1, previous)


def _record_installs(monkeypatch: Any) -> list[tuple[Any, float]]:
    from pheasant.deployment import serving

    calls: list[tuple[Any, float]] = []
    monkeypatch.setattr(
        serving,
        "install_drain_handler",
        lambda state, seconds, **kwargs: calls.append((state, seconds)),
    )
    return calls


def test_no_drain_handler_is_installed_when_the_delay_is_zero(
    tmp_path: Path, monkeypatch: Any
) -> None:
    config = _config(tmp_path, state_name="no-drain")
    assert config.server.api.drain_seconds == 0

    calls = _record_installs(monkeypatch)
    with TestClient(create_app(config)):
        pass
    assert calls == []


def test_the_drain_handler_is_installed_from_the_lifespan(tmp_path: Path, monkeypatch: Any) -> None:
    config = _config(tmp_path, state_name="drain-install", drain_seconds=2)
    calls = _record_installs(monkeypatch)
    app = create_app(config)
    with TestClient(app):
        pass

    assert len(calls) == 1
    state, seconds = calls[0]
    assert state is app.state.drain
    assert seconds == 2.0


def test_max_concurrent_requests_raises_the_thread_pool_budget(tmp_path: Path) -> None:
    import anyio.to_thread

    config = _config(tmp_path, state_name="pool-budget", max_concurrent=80)
    app = create_app(config)

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        total = client.portal.call(
            lambda: anyio.to_thread.current_default_thread_limiter().total_tokens
        )
    assert total >= 80, "the pool was not raised to match max_concurrent_requests"


def test_installing_off_the_main_thread_does_not_break_startup(tmp_path: Path) -> None:
    config = _config(tmp_path, state_name="drain-thread", drain_seconds=2)
    with TestClient(create_app(config)) as client:
        assert client.get("/health").status_code == 200


def test_the_mcp_server_is_stateless(tmp_path: Path) -> None:
    pytest.importorskip("mcp", reason="the [mcp] extra is optional")
    fastapi_testclient = pytest.importorskip("fastapi.testclient")

    from pheasant.api.app import create_app
    from pheasant.mcp_server.server import streamable_http_app

    config = _config(tmp_path, state_name="mcp")

    app = streamable_http_app(config)
    assert app is not None, "the streamable-http transport is on by default"
    session_manager = app.routes[0].endpoint.app.session_manager
    assert session_manager.stateless is True
    assert session_manager.json_response is True

    served = create_app(_config(tmp_path, state_name="mcp-replica"))
    try:
        with fastapi_testclient.TestClient(served, base_url="http://localhost:8765") as client:
            headers = {"accept": "application/json, text/event-stream"}
            handshake = client.post(
                "/mcp/",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "pheasant-tests", "version": "1"},
                    },
                },
                headers=headers,
            )
            assert handshake.status_code == 200, handshake.text[:200]
            assert not [k for k in handshake.headers if k.lower() == "mcp-session-id"], (
                "a session id makes the replica count a lie: an agent handed one "
                "must come back to the replica that issued it"
            )

            cold = client.post(
                "/mcp/",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "list_knowledge_bases", "arguments": {}},
                },
                headers={**headers, "MCP-Protocol-Version": "2025-11-25"},
            )
            assert cold.status_code == 200, (
                f"a replica that never saw the handshake refused the call: {cold.text[:200]}"
            )
            listed = json.loads(cold.json()["result"]["content"][0]["text"])
            assert listed["knowledge_bases"], "the cold call answered, but with nothing in it"
            assert not [k for k in cold.headers if k.lower() == "mcp-session-id"]
    finally:
        served.state.engine.close()


def test_the_mcp_instructions_do_not_advertise_a_removed_tool(tmp_path: Path) -> None:
    pytest.importorskip("mcp", reason="the [mcp] extra is optional")

    from pheasant.mcp_server.server import create_mcp_server

    server = create_mcp_server(_config(tmp_path, state_name="mcp-instructions"))
    assert "obsidian" not in (server.instructions or "").lower()
