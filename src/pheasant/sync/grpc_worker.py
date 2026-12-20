from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

from pheasant.sync.remote_worker import RemoteWorkerError
from pheasant.telemetry.interactions import inject_traceparent
from pheasant.telemetry.spans import instrument

logger = logging.getLogger(__name__)

PROTO_PATH = Path(__file__).with_name("proto") / "pheasant_worker.proto"

SERVICE = "pheasant.worker.v1.PreparationWorker"
PREPARE_METHOD = f"/{SERVICE}/PrepareBatch"
CHECK_METHOD = f"/{SERVICE}/Check"

DEFAULT_PORT = 8766

MAX_MESSAGE_BYTES = 1024 * 1024 * 1024 + 16 * 1024 * 1024

_LOADED: tuple[Any, Any] | None = None
_LOAD_LOCK = threading.Lock()


class GrpcUnavailable(RemoteWorkerError): ...


def load_protos() -> tuple[Any, Any]:
    global _LOADED
    if _LOADED is not None:
        return _LOADED
    with _LOAD_LOCK:
        if _LOADED is not None:
            return _LOADED
        try:
            import grpc
        except ImportError as exc:  # pragma: no cover - exercised by the gate test
            raise GrpcUnavailable(
                "the gRPC worker transport needs the [grpc] extra: pip install 'pheasant[grpc]'"
            ) from exc
        import sys

        directory = str(PROTO_PATH.parent)
        added = directory not in sys.path
        if added:
            sys.path.insert(0, directory)
        try:
            _LOADED = grpc.protos_and_services(PROTO_PATH.name)
        except ImportError as exc:
            raise GrpcUnavailable(
                "the gRPC worker transport needs grpcio-tools to compile its "
                ".proto: pip install 'pheasant[grpc]'"
            ) from exc
        finally:
            if added:
                try:
                    sys.path.remove(directory)
                except ValueError:  # pragma: no cover - concurrent mutation
                    pass
    return _LOADED


def grpc_available() -> bool:
    try:
        load_protos()
    except GrpcUnavailable:
        return False
    return True


def _target(url: str) -> str:
    target = url.strip()
    for prefix in ("grpc://", "grpcs://", "http://", "https://"):
        if target.startswith(prefix):
            target = target[len(prefix) :]
            break
    target = target.rstrip("/")
    if ":" not in target:
        target = f"{target}:{DEFAULT_PORT}"
    return target


def _secure(url: str) -> bool:
    return url.strip().startswith(("grpcs://", "https://"))


class GrpcTransport:
    def __init__(self) -> None:
        self._pb2, self._pb2_grpc = load_protos()
        self._channels: dict[str, Any] = {}
        self._channels_lock = threading.Lock()

    def _new_channel(self, url: str) -> Any:
        import grpc

        options = [
            ("grpc.max_send_message_length", MAX_MESSAGE_BYTES),
            ("grpc.max_receive_message_length", MAX_MESSAGE_BYTES),
            ("grpc.keepalive_time_ms", 30_000),
            ("grpc.lb_policy_name", "round_robin"),
        ]
        target = _target(url)
        if _secure(url):
            return grpc.secure_channel(target, grpc.ssl_channel_credentials(), options=options)
        return grpc.insecure_channel(target, options=options)

    def _channel(self, url: str) -> Any:
        with self._channels_lock:
            channel = self._channels.get(url)
            if channel is None:
                channel = self._new_channel(url)
                self._channels[url] = channel
            return channel

    def _drop_channel(self, url: str, channel: Any) -> None:
        with self._channels_lock:
            if self._channels.get(url) is channel:
                self._channels.pop(url, None)
        self.discard(channel)

    def discard(self, connection: Any) -> None:
        try:
            connection.close()
        except Exception:  # pragma: no cover - closing a dead channel
            pass

    @instrument("grpc.post", attributes={"rpc.system": "grpc", "rpc.service": "PreparationWorker"})
    def post(
        self,
        connection: Any | None,
        url: str,
        tasks: list[dict[str, Any]],
        keys: list[str],
        *,
        token: str,
        timeout: float,
        deadline_seconds: float | None,
    ) -> tuple[dict[str, Any], Any | None]:
        import grpc

        channel = connection if connection is not None else self._channel(url)
        stub = self._pb2_grpc.PreparationWorkerStub(channel)
        budget = timeout if deadline_seconds is None else max(0.001, min(timeout, deadline_seconds))
        requests = [
            request_from_task(self._pb2, task, keys[position] if position < len(keys) else "")
            for position, task in enumerate(tasks)
        ]
        try:
            responses = list(
                stub.PrepareBatch(
                    iter(requests),
                    timeout=budget,
                    metadata=tuple(
                        inject_traceparent({"authorization": f"Bearer {token}"}).items()
                    ),
                )
            )
        except grpc.RpcError as exc:
            self._drop_channel(url, channel)
            raise _from_rpc_error(exc, url) from exc
        results: list[dict[str, Any]] = []
        for response in responses:
            if response.error:
                results.append({"error": response.error})
                continue
            results.append(
                {"parsed": json.loads(response.parsed_json) if response.parsed_json else None}
            )
        return {"results": results}, None

    @instrument(
        "grpc.extract_pages", attributes={"rpc.system": "grpc", "rpc.service": "PreparationWorker"}
    )
    def extract_pages(
        self,
        url: str,
        content: bytes,
        first: int,
        stop: int,
        *,
        token: str,
        timeout: float,
        math: bool = False,
    ) -> list[str]:
        import grpc

        from pheasant.sync.worker_pool import TaskRejected

        channel = self._channel(url)
        stub = self._pb2_grpc.PreparationWorkerStub(channel)
        request = self._pb2.ExtractPagesRequest(
            content=content, first_page=first, stop_page=stop, math=math
        )
        try:
            response = stub.ExtractPages(
                request,
                timeout=timeout,
                metadata=tuple(inject_traceparent({"authorization": f"Bearer {token}"}).items()),
            )
        except grpc.RpcError as exc:
            if exc.code() != grpc.StatusCode.UNIMPLEMENTED:
                self._drop_channel(url, channel)
            raise _from_rpc_error(exc, url) from exc
        if response.error:
            raise TaskRejected(response.error)
        from pheasant.ingestion.pdf_pages import pdf_reader_version

        if response.reader_version != pdf_reader_version(math):
            raise TaskRejected(
                f"worker reads PDFs with {response.reader_version or '(no reader)'}, "
                f"this process with {pdf_reader_version(math) or '(none)'}"
            )
        return list(response.pages)

    def close(self) -> None:
        with self._channels_lock:
            channels = list(self._channels.values())
            self._channels.clear()
        for channel in channels:
            self.discard(channel)


def _from_rpc_error(exc: Any, url: str) -> Exception:
    import grpc

    from pheasant.sync.worker_pool import TaskRejected, _Retryable

    code = exc.code()
    detail = (exc.details() or "")[:200]
    retryable = {
        grpc.StatusCode.UNAVAILABLE,
        grpc.StatusCode.DEADLINE_EXCEEDED,
        grpc.StatusCode.RESOURCE_EXHAUSTED,
        grpc.StatusCode.ABORTED,
        grpc.StatusCode.INTERNAL,
        grpc.StatusCode.UNKNOWN,
    }
    if code in retryable:
        return _Retryable(f"{code.name} from {url}: {detail}")
    if code in {grpc.StatusCode.UNAUTHENTICATED, grpc.StatusCode.PERMISSION_DENIED}:
        return RemoteWorkerError(f"{code.name} from {url}: {detail}")
    if code == grpc.StatusCode.UNIMPLEMENTED:
        return RemoteWorkerError(f"{code.name} from {url}: {detail}")
    return TaskRejected(f"{code.name} from {url}: {detail}")


def request_from_task(pb2: Any, task: dict[str, Any], key: str) -> Any:
    import base64

    payload = dict(task.get("payload") or {})
    encoded = payload.pop("content_base64", "")
    content = base64.b64decode(encoded, validate=True) if encoded else b""
    git_metadata = task.get("git_metadata")
    extractor = task.get("extractor")
    return pb2.PrepareRequest(
        idempotency_key=key,
        source_json=json.dumps(task.get("source") or {}, separators=(",", ":")),
        item_json=json.dumps(task.get("item") or {}, separators=(",", ":")),
        content=content,
        payload_meta_json=json.dumps(payload, separators=(",", ":")),
        git_metadata_json=(
            "" if git_metadata is None else json.dumps(git_metadata, separators=(",", ":"))
        ),
        extractor_json=("" if extractor is None else json.dumps(extractor, separators=(",", ":"))),
    )


def task_from_request(request: Any) -> dict[str, Any]:
    import base64

    payload = json.loads(request.payload_meta_json) if request.payload_meta_json else {}
    payload["content_base64"] = base64.b64encode(request.content).decode("ascii")
    return {
        "source": json.loads(request.source_json) if request.source_json else {},
        "item": json.loads(request.item_json) if request.item_json else {},
        "payload": payload,
        "git_metadata": (
            json.loads(request.git_metadata_json) if request.git_metadata_json else None
        ),
        "extractor": json.loads(request.extractor_json) if request.extractor_json else None,
    }


class PreparationWorkerServicer:
    def __init__(self, config: Any, cache: Any | None = None, *, version: str = "") -> None:
        from pheasant.sync.remote_worker import ResultCache

        self.config = config
        self.cache = cache if cache is not None else ResultCache()
        self.version = version

    def _authenticate(self, context: Any) -> None:
        import grpc

        from pheasant.security.service_auth import (
            WORKER_PREPARE,
            inbound_configured,
            inbound_method,
        )

        concurrency = self.config.sync.concurrency
        if not concurrency.remote_worker_enabled:
            context.abort(grpc.StatusCode.UNIMPLEMENTED, "remote indexing worker is disabled")
        token_env = concurrency.remote_worker_token_env
        identity = self.config.security.service_identity
        if not inbound_configured(token_env, identity):
            context.abort(
                grpc.StatusCode.UNAVAILABLE,
                f"Remote indexing requires a token in environment variable {token_env!r}",
            )
        authorization = ""
        for name, value in context.invocation_metadata():
            if name.lower() == "authorization":
                authorization = str(value)
                break
        if inbound_method(authorization, token_env, WORKER_PREPARE, identity) is None:
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "invalid indexing worker token")

    @instrument(
        "grpc.PrepareBatch",
        kind="SERVER",
        inbound=True,
        attributes={"rpc.system": "grpc", "rpc.service": "PreparationWorker"},
    )
    def PrepareBatch(self, request_iterator: Any, context: Any):  # noqa: N802 - gRPC spelling
        import grpc

        from pheasant.sync.remote_worker import prepare_task

        pb2, _ = load_protos()
        self._authenticate(context)
        prepared_count = 0
        cached_count = 0
        refused_count = 0
        for request in request_iterator:
            remaining = context.time_remaining()
            if remaining is not None and remaining <= 0:
                context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "caller deadline passed")
            key = request.idempotency_key
            if key:
                found, cached = self.cache.get(key)
                if found:
                    cached_count += 1
                    yield pb2.PrepareResponse(
                        idempotency_key=key,
                        parsed_json=json.dumps(cached) if cached is not None else "",
                        cached=True,
                    )
                    continue
            try:
                parsed = prepare_task(task_from_request(request))
            except (KeyError, TypeError, ValueError, RemoteWorkerError) as exc:
                refused_count += 1
                yield pb2.PrepareResponse(idempotency_key=key, error=str(exc))
                continue
            if key:
                self.cache.put(key, parsed)
            prepared_count += 1
            yield pb2.PrepareResponse(
                idempotency_key=key,
                parsed_json=json.dumps(parsed) if parsed is not None else "",
            )
        logger.info(
            "gRPC preparation batch complete: prepared=%d cached=%d refused=%d",
            prepared_count,
            cached_count,
            refused_count,
        )

    @instrument(
        "grpc.ExtractPages",
        kind="SERVER",
        inbound=True,
        attributes={"rpc.system": "grpc", "rpc.service": "PreparationWorker"},
    )
    def ExtractPages(self, request: Any, context: Any):  # noqa: N802 - gRPC spelling
        import grpc

        from pheasant.ingestion.pdf_pages import pdf_page_texts, pdf_reader_version

        pb2, _ = load_protos()
        self._authenticate(context)
        remaining = context.time_remaining()
        if remaining is not None and remaining <= 0:
            context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "caller deadline passed")
        first, stop = int(request.first_page), int(request.stop_page)
        if stop < first:
            return pb2.ExtractPagesResponse(error=f"empty page range [{first}, {stop})")
        try:
            pages = pdf_page_texts(request.content, first, stop, math=bool(request.math))
            for page in pages:
                page.encode("utf-8")
        except Exception as exc:  # noqa: BLE001 - any PDF reader failure is the task's
            return pb2.ExtractPagesResponse(error=f"{type(exc).__name__}: {exc}"[:500])
        logger.info("gRPC page extraction complete: pages %d-%d", first, first + len(pages))
        return pb2.ExtractPagesResponse(
            pages=pages, reader_version=pdf_reader_version(bool(request.math))
        )

    def Check(self, request: Any, context: Any):  # noqa: N802 - gRPC spelling
        pb2, _ = load_protos()
        concurrency = self.config.sync.concurrency
        return pb2.HealthResponse(
            ready=bool(concurrency.remote_worker_enabled), version=self.version
        )


def serve(
    config: Any,
    *,
    host: str = "0.0.0.0",  # noqa: S104 - a worker is addressed from other pods
    port: int = DEFAULT_PORT,
    max_workers: int = 8,
    version: str = "",
) -> Any:
    from concurrent.futures import ThreadPoolExecutor

    _pb2, pb2_grpc = load_protos()
    from pheasant.telemetry.interactions import configure_tracing

    os.environ["PHEASANT_ROLE"] = "worker"
    configure_tracing(config.observability)

    import grpc

    server = grpc.server(
        ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="pheasant-grpc"),
        options=[
            ("grpc.max_send_message_length", MAX_MESSAGE_BYTES),
            ("grpc.max_receive_message_length", MAX_MESSAGE_BYTES),
        ],
    )
    pb2_grpc.add_PreparationWorkerServicer_to_server(
        PreparationWorkerServicer(config, version=version), server
    )
    bound = server.add_insecure_port(f"{host}:{port}")
    server.start()
    logger.info("gRPC preparation worker listening on %s:%s", host, bound)
    return server
