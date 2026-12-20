from __future__ import annotations

import hashlib
import logging
import tempfile
import threading
from pathlib import Path

from pheasant.sandbox.wasm_runtime import WasmRuntimeUnavailable

logger = logging.getLogger(__name__)

try:
    import wasmtime
except ImportError:  # pragma: no cover - exercised only without the [wasm] extra
    wasmtime = None  # type: ignore[assignment]

_ACCEL_WASM_PATH = Path(__file__).parent / "accel.wasm"

_lock = threading.Lock()
_engine: wasmtime.Engine | None = None
_module: wasmtime.Module | None = None


def _cache_dir() -> Path:
    return Path(tempfile.gettempdir()) / "pheasant-wasm-cache"


def _cache_path(wasm_bytes: bytes) -> Path:
    digest = hashlib.sha256(wasm_bytes).hexdigest()[:16]
    return _cache_dir() / f"accel-{digest}.cwasm"


def _compile_and_cache(engine: wasmtime.Engine, wasm_bytes: bytes) -> wasmtime.Module:
    module = wasmtime.Module(engine, wasm_bytes)
    try:
        cache_path = _cache_path(wasm_bytes)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = cache_path.with_suffix(".tmp")
        tmp_path.write_bytes(module.serialize())
        tmp_path.replace(cache_path)
    except OSError as exc:
        logger.warning(
            "could not write WASM AOT cache (falling back to per-process compile): %s", exc
        )
    return module


def _load_module(engine: wasmtime.Engine, wasm_bytes: bytes) -> wasmtime.Module:
    cache_path = _cache_path(wasm_bytes)
    if cache_path.exists():
        try:
            return wasmtime.Module.deserialize_file(engine, str(cache_path))
        except wasmtime.WasmtimeError as exc:
            logger.info("WASM AOT cache entry unusable, recompiling: %s", exc)
    return _compile_and_cache(engine, wasm_bytes)


def _engine_and_module() -> tuple[wasmtime.Engine, wasmtime.Module]:
    global _engine, _module
    if wasmtime is None:
        raise WasmRuntimeUnavailable(
            "the WASM accelerator needs the optional 'wasmtime' dependency. "
            "Install with: pip install 'pheasant-kb[wasm]'"
        )
    with _lock:
        if _module is None:
            config = wasmtime.Config()
            config.consume_fuel = True
            _engine = wasmtime.Engine(config)
            wasm_bytes = _ACCEL_WASM_PATH.read_bytes()
            _module = _load_module(_engine, wasm_bytes)
        assert _engine is not None
        return _engine, _module


def new_instance() -> tuple[wasmtime.Store, wasmtime.Instance]:
    engine, module = _engine_and_module()
    store = wasmtime.Store(engine)
    store.set_fuel(50_000_000_000)
    store.set_limits(memory_size=512 * 1024 * 1024)
    linker = wasmtime.Linker(engine)
    instance = linker.instantiate(store, module)
    return store, instance


def reset_for_tests() -> None:
    global _engine, _module
    with _lock:
        _engine = None
        _module = None
