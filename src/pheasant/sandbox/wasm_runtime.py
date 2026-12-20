from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from pheasant.sync.connectors import ConnectorUnavailable, require_fetchable_url

logger = logging.getLogger(__name__)

try:
    import wasmtime
except ImportError:  # pragma: no cover - exercised only without the [wasm] extra
    wasmtime = None  # type: ignore[assignment]


def wasm_available() -> bool:
    return wasmtime is not None


class WasmRuntimeUnavailable(RuntimeError): ...


class SandboxError(RuntimeError): ...


class SandboxFuelExhausted(SandboxError): ...


class SandboxMemoryLimitExceeded(SandboxError): ...


class SandboxCapabilityDenied(SandboxError): ...


class SandboxTrapped(SandboxError): ...


def _require_wasmtime() -> None:
    if wasmtime is None:
        raise WasmRuntimeUnavailable(
            "the WASM sandbox needs the optional 'wasmtime' dependency. "
            "Install with: pip install 'pheasant-kb[wasm]'"
        )


@dataclass(frozen=True)
class SandboxLimits:
    fuel: int = 10_000_000
    max_memory_bytes: int = 64 * 1024 * 1024


HostFetcher = Callable[[str], bytes]


@dataclass
class HostCapabilities:
    allowed_hosts: frozenset[str] = field(default_factory=frozenset)
    fetcher: HostFetcher | None = None

    def check_and_fetch(self, url: str) -> bytes:
        try:
            require_fetchable_url(url)
        except ConnectorUnavailable as exc:
            raise SandboxCapabilityDenied(str(exc)) from exc
        host = (urlsplit(url).hostname or "").lower()
        if host not in self.allowed_hosts:
            raise SandboxCapabilityDenied(
                f"guest requested {url!r}; host {host!r} is not in connector.allowed_hosts"
            )
        if self.fetcher is None:
            raise SandboxCapabilityDenied("no host_fetch implementation configured for this source")
        return self.fetcher(url)


_TRAP_EXCEPTIONS: dict[str, type[SandboxError]] = {}


def _trap_exception_map() -> dict[str, type[SandboxError]]:
    if not _TRAP_EXCEPTIONS and wasmtime is not None:
        _TRAP_EXCEPTIONS.update(
            {
                wasmtime.TrapCode.OUT_OF_FUEL.name: SandboxFuelExhausted,
                wasmtime.TrapCode.MEMORY_OUT_OF_BOUNDS.name: SandboxMemoryLimitExceeded,
                wasmtime.TrapCode.ALLOCATION_TOO_LARGE.name: SandboxMemoryLimitExceeded,
            }
        )
    return _TRAP_EXCEPTIONS


def guest_failures() -> tuple[type[BaseException], ...]:
    if wasmtime is None:  # pragma: no cover - no [wasm] extra installed
        return ()
    return (wasmtime.Trap, wasmtime.WasmtimeError)


def translate_trap(trap: Any, export_name: str) -> SandboxError:
    code = getattr(trap, "trap_code", None)
    name = code.name if code is not None else None
    exc_type = _trap_exception_map().get(name, SandboxTrapped)
    return exc_type(f"{export_name!r} trapped ({name or 'unknown'}): {trap}")


class WasmSandbox:
    def __init__(
        self,
        wasm: str | bytes,
        *,
        limits: SandboxLimits | None = None,
        capabilities: HostCapabilities | None = None,
    ) -> None:
        _require_wasmtime()
        assert wasmtime is not None
        self.limits = limits or SandboxLimits()
        self.capabilities = capabilities or HostCapabilities()
        self._pending_fetch: bytes | None = None

        config = wasmtime.Config()
        config.consume_fuel = True
        self._engine = wasmtime.Engine(config)
        self._module = wasmtime.Module(self._engine, wasm)
        self._store = wasmtime.Store(self._engine)
        self._store.set_fuel(self.limits.fuel)
        self._store.set_limits(memory_size=self.limits.max_memory_bytes)

        linker = wasmtime.Linker(self._engine)
        i32 = wasmtime.ValType.i32()
        linker.define_func(
            "env",
            "host_fetch_len",
            wasmtime.FuncType([i32, i32], [i32]),
            self._host_fetch_len,
            access_caller=True,
        )
        linker.define_func(
            "env",
            "host_fetch_read",
            wasmtime.FuncType([i32, i32], [i32]),
            self._host_fetch_read,
            access_caller=True,
        )
        try:
            self._instance = linker.instantiate(self._store, self._module)
        except wasmtime.WasmtimeError as exc:
            raise SandboxCapabilityDenied(
                f"guest module requires a capability this sandbox does not grant: {exc}"
            ) from exc

    def _guest_memory(self, caller: Any) -> Any:
        memory = caller.get("memory")
        if memory is None:
            raise SandboxError("guest module does not export linear memory named 'memory'")
        return memory

    def _host_fetch_len(self, caller: Any, url_ptr: int, url_len: int) -> int:
        memory = self._guest_memory(caller)
        raw = bytes(memory.read(caller, url_ptr, url_ptr + url_len))
        url = raw.decode("utf-8", errors="replace")
        try:
            self._pending_fetch = self.capabilities.check_and_fetch(url)
        except SandboxCapabilityDenied as exc:
            logger.warning("wasm guest host_fetch denied: %s", exc)
            self._pending_fetch = None
            return -1
        return len(self._pending_fetch)

    def _host_fetch_read(self, caller: Any, out_ptr: int, out_len: int) -> int:
        data = self._pending_fetch
        if data is None or len(data) > out_len:
            return -1
        memory = self._guest_memory(caller)
        memory.write(caller, data, out_ptr)
        self._pending_fetch = None
        return len(data)

    def call(self, export_name: str, *args: int) -> Any:
        exports = self._instance.exports(self._store)
        func = exports.get(export_name)
        if func is None:
            raise SandboxError(f"guest module has no export {export_name!r}")
        try:
            return func(self._store, *args)
        except guest_failures() as trap:
            raise translate_trap(trap, export_name) from trap

    def read_memory(self, offset: int, length: int) -> bytes:
        exports = self._instance.exports(self._store)
        memory = exports.get("memory")
        if memory is None:
            raise SandboxError("guest module does not export linear memory named 'memory'")
        return bytes(memory.read(self._store, offset, offset + length))

    def write_memory(self, offset: int, data: bytes) -> None:
        exports = self._instance.exports(self._store)
        memory = exports.get("memory")
        if memory is None:
            raise SandboxError("guest module does not export linear memory named 'memory'")
        memory.write(self._store, data, offset)

    def fuel_consumed(self) -> int:
        return self.limits.fuel - self._store.get_fuel()
