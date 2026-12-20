from __future__ import annotations

import hashlib
import logging
import struct
import tempfile
import threading
from pathlib import Path

from pheasant.ingestion._modal import sidecar_text as _sidecar_text
from pheasant.ingestion.extractor import (
    DocumentExtractor,
    _format_for,
    _tidy,
    extract_builtin,
    iter_pdf_content_streams,
)
from pheasant.sandbox.wasm_runtime import (
    SandboxError,
    WasmRuntimeUnavailable,
    guest_failures,
    translate_trap,
)

logger = logging.getLogger(__name__)

try:
    import wasmtime
except ImportError:  # pragma: no cover - exercised only without the [wasm] extra
    wasmtime = None  # type: ignore[assignment]

_ACCEL_WASM_PATH = Path(__file__).resolve().parents[1] / "sandbox" / "accel" / "accel.wasm"

SANDBOX_FUEL = 2_000_000_000
SANDBOX_MAX_MEMORY_BYTES = 128 * 1024 * 1024

_lock = threading.Lock()
_engine: object | None = None
_module: object | None = None


def _cache_path(wasm_bytes: bytes) -> Path:
    digest = hashlib.sha256(wasm_bytes).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / "pheasant-wasm-cache" / f"extract-{digest}.cwasm"


def _engine_and_module() -> tuple[object, object]:
    global _engine, _module
    if wasmtime is None:
        raise WasmRuntimeUnavailable(
            "ingestion.extractor.provider='sandboxed' needs the optional 'wasmtime' "
            "dependency. Install with: pip install 'pheasant-kb[wasm]' "
            "(or choose provider 'auto'/'native'/'builtin')"
        )
    with _lock:
        if _module is None:
            config = wasmtime.Config()
            config.consume_fuel = True
            engine = wasmtime.Engine(config)
            wasm_bytes = _ACCEL_WASM_PATH.read_bytes()
            cache = _cache_path(wasm_bytes)
            module = None
            if cache.exists():
                try:
                    module = wasmtime.Module.deserialize_file(engine, str(cache))
                except wasmtime.WasmtimeError as exc:
                    logger.info("extraction WASM cache unusable, recompiling: %s", exc)
            if module is None:
                module = wasmtime.Module(engine, wasm_bytes)
                try:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    tmp = cache.with_suffix(".tmp")
                    tmp.write_bytes(module.serialize())
                    tmp.replace(cache)
                except OSError as exc:
                    logger.warning("could not write extraction WASM cache: %s", exc)
            _engine, _module = engine, module
        assert _engine is not None and _module is not None
        return _engine, _module


def scan_pdf_content_stream_wasm(stream: bytes) -> str:
    if not stream:
        return ""
    engine, module = _engine_and_module()
    assert wasmtime is not None

    store = wasmtime.Store(engine)
    store.set_fuel(SANDBOX_FUEL)
    store.set_limits(memory_size=SANDBOX_MAX_MEMORY_BYTES)
    linker = wasmtime.Linker(engine)
    instance = linker.instantiate(store, module)
    exports = instance.exports(store)

    try:
        in_ptr = exports["wasm_alloc"](store, len(stream))
        exports["memory"].write(store, stream, in_ptr)
        out_len_ptr = exports["wasm_alloc"](store, 4)
        out_ptr = exports["pdf_scan_text"](store, in_ptr, len(stream), out_len_ptr)
        (out_len,) = struct.unpack(
            "<I", bytes(exports["memory"].read(store, out_len_ptr, out_len_ptr + 4))
        )
        raw = bytes(exports["memory"].read(store, out_ptr, out_ptr + out_len))
    except guest_failures() as trap:
        raise translate_trap(trap, "pdf_scan_text") from trap
    return raw.decode("utf-8", errors="replace")


def lex_pdf_wasm(data: bytes) -> list[tuple[int, bytes]]:
    from pheasant.ingestion.pdf_objects import deserialize_tokens

    if not data:
        return []
    engine, module = _engine_and_module()
    assert wasmtime is not None
    store = wasmtime.Store(engine)
    store.set_fuel(SANDBOX_FUEL)
    store.set_limits(memory_size=SANDBOX_MAX_MEMORY_BYTES)
    instance = wasmtime.Linker(engine).instantiate(store, module)
    exports = instance.exports(store)
    try:
        in_ptr = exports["wasm_alloc"](store, len(data))
        exports["memory"].write(store, data, in_ptr)
        out_len_ptr = exports["wasm_alloc"](store, 4)
        out_ptr = exports["pdf_lex"](store, in_ptr, len(data), out_len_ptr)
        (out_len,) = struct.unpack(
            "<I", bytes(exports["memory"].read(store, out_len_ptr, out_len_ptr + 4))
        )
        raw = bytes(exports["memory"].read(store, out_ptr, out_ptr + out_len))
    except guest_failures() as trap:
        logger.warning("sandboxed PDF lexer rejected input: %s", translate_trap(trap, "pdf_lex"))
        return []
    return deserialize_tokens(raw)


def extract_pdf_text_sandboxed(content: bytes, math: bool = False) -> str:
    from pheasant.ingestion.extractor import MAX_TOTAL_TEXT_CHARS

    if math:
        try:
            from pheasant.ingestion.pdf_glyphs import math_text

            rewritten = math_text(content, lexer=lex_pdf_wasm, scan=_scan_or_empty)
        except Exception as exc:  # noqa: BLE001 - equations are an improvement, never a failure
            logger.warning("sandboxed PDF equation reading failed (%s); using the plain scan", exc)
            rewritten = None
        if rewritten is not None:
            return _tidy(rewritten)
    parts: list[str] = []
    total = 0
    for stream in iter_pdf_content_streams(content):
        try:
            text = scan_pdf_content_stream_wasm(stream)
        except SandboxError as exc:
            logger.warning("sandboxed PDF scan rejected a content stream: %s", exc)
            continue
        if not text.strip():
            continue
        parts.append(text)
        total += len(text)
        if total >= MAX_TOTAL_TEXT_CHARS:
            break
    return _tidy("\n".join(parts))


def _scan_or_empty(stream: bytes) -> str:
    try:
        return scan_pdf_content_stream_wasm(stream)
    except SandboxError as exc:
        logger.warning("sandboxed PDF scan rejected a content stream: %s", exc)
        return ""


class SandboxedExtractor:
    def __init__(
        self,
        fallback: DocumentExtractor | None = None,
        model: str = "sandboxed",
        math: bool = False,
    ):
        self.model = model
        self.calls = 0
        self.math = math
        self._fallback = fallback
        _engine_and_module()

    def extract(self, content: bytes, relative_path: str, sidecar: bytes | None = None) -> str:
        authored = _sidecar_text(sidecar)
        if authored is not None:
            return authored
        self.calls += 1
        kind = _format_for(relative_path)
        if kind == "pdf":
            return extract_pdf_text_sandboxed(content, math=self.math)
        return extract_builtin(kind, content, math=self.math)


def reset_for_tests() -> None:
    global _engine, _module
    with _lock:
        _engine = None
        _module = None
