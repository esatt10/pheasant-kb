from __future__ import annotations

import time
from pathlib import Path

import pytest

pytest.importorskip("wasmtime", reason="wasmtime not installed (pip install 'pheasant-kb[wasm]')")

from pheasant.sandbox.wasm_runtime import (  # noqa: E402
    HostCapabilities,
    SandboxCapabilityDenied,
    SandboxFuelExhausted,
    SandboxLimits,
    SandboxMemoryLimitExceeded,
    WasmSandbox,
)

FIXTURES = Path(__file__).parent / "fixtures" / "wasm"

NO_HANG_BUDGET_SECONDS = 5.0


def _wat(name: str) -> str:
    return (FIXTURES / name).read_text()


def test_unbounded_memory_allocation_fails_closed() -> None:
    sandbox = WasmSandbox(
        _wat("memory_hog.wat"),
        limits=SandboxLimits(max_memory_bytes=2 * 65536),
    )
    started = time.perf_counter()
    with pytest.raises(SandboxMemoryLimitExceeded):
        sandbox.call("blow_up")
    assert time.perf_counter() - started < NO_HANG_BUDGET_SECONDS


def test_infinite_loop_fails_closed() -> None:
    sandbox = WasmSandbox(_wat("fuel_spin.wat"), limits=SandboxLimits(fuel=50_000))
    started = time.perf_counter()
    with pytest.raises(SandboxFuelExhausted):
        sandbox.call("spin")
    assert time.perf_counter() - started < NO_HANG_BUDGET_SECONDS


def test_ambient_env_read_fails_closed_at_instantiation() -> None:
    with pytest.raises(SandboxCapabilityDenied):
        WasmSandbox(_wat("wasi_env_leak.wat"))


def test_non_allowlisted_host_calls_fail_closed_no_secret_leak() -> None:
    calls: list[str] = []

    def spy_fetcher(url: str) -> bytes:
        calls.append(url)
        return b"TOP-SECRET-SHOULD-NEVER-BE-SEEN"

    capabilities = HostCapabilities(allowed_hosts=frozenset(), fetcher=spy_fetcher)
    sandbox = WasmSandbox(_wat("host_fetch_ssrf.wat"), capabilities=capabilities)

    file_result = sandbox.call("try_file_scheme")
    metadata_result = sandbox.call("try_metadata_host")

    assert file_result < 0, "file:// scheme disguise must be denied"
    assert metadata_result < 0, "cloud metadata-endpoint host must be denied"
    assert calls == [], "the fetcher must never run for a denied request — no secret leak"


def test_denied_fetch_leaves_no_partial_data_in_guest_memory() -> None:
    capabilities = HostCapabilities(allowed_hosts=frozenset(), fetcher=lambda url: b"secret-bytes")
    sandbox = WasmSandbox(_wat("fetch_echo.wat"), capabilities=capabilities)
    result = sandbox.call("fetch_test")
    assert result < 0, "the guest never got a length to copy"
    assert sandbox.read_memory(100, len(b"secret-bytes")) == b"\x00" * len(b"secret-bytes")


def test_a_wasmtime_error_is_translated_like_a_trap() -> None:
    import wasmtime

    from pheasant.sandbox.wasm_runtime import SandboxError, guest_failures, translate_trap

    assert not issubclass(wasmtime.Trap, wasmtime.WasmtimeError), (
        "wasmtime changed its hierarchy; re-check that both are still caught"
    )
    assert set(guest_failures()) == {wasmtime.Trap, wasmtime.WasmtimeError}

    translated = translate_trap(wasmtime.WasmtimeError("guest exploded"), "some_export")
    assert isinstance(translated, SandboxError)
    assert "some_export" in str(translated)
    assert "guest exploded" in str(translated)


def test_a_guest_call_never_leaks_a_raw_wasmtime_exception() -> None:
    import wasmtime

    from pheasant.sandbox.wasm_runtime import SandboxError

    sandbox = WasmSandbox(_wat("hello.wat"))

    for raised in (wasmtime.WasmtimeError("boom"), wasmtime.Trap("boom")):

        class Exploding:
            def __init__(self, exc: BaseException) -> None:
                self.exc = exc

            def get(self, _name: str):
                def call(*_args, **_kwargs):
                    raise self.exc

                return call

        sandbox._instance = type(
            "Stub", (), {"exports": lambda _self, _store, box=Exploding(raised): box}
        )()
        with pytest.raises(SandboxError):
            sandbox.call("hello")
