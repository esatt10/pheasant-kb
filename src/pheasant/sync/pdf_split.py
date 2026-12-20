from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from pheasant import cancel_scope
from pheasant.ingestion.extractor import math_enabled
from pheasant.ingestion.pdf_pages import pdf_page_count, pdf_page_texts
from pheasant.sync.preparation import _remote_inflight_batches
from pheasant.sync.remote_worker import RemoteWorkerError, configured_token

logger = logging.getLogger(__name__)

_ATTACH_LOCK = threading.Lock()


class RemotePdfPages:
    def __init__(
        self,
        urls: list[str],
        token_env: str,
        *,
        pages_per_task: int,
        timeout: float,
        max_parallel_files: int = 1,
        max_inflight: int = 0,
        transport: str = "grpc",
        pool_factory: Any = None,
        math: bool = False,
        identity: Any = None,
    ) -> None:
        self.urls = list(urls)
        self.token_env = token_env
        self.identity = identity
        self.pages_per_task = max(1, int(pages_per_task))
        self.timeout = float(timeout)
        self.max_parallel_files = max(1, int(max_parallel_files or 1))
        self.max_inflight = int(max_inflight or 0)
        self.transport = transport
        self._pool_factory = pool_factory
        self.math = bool(math)
        self._pool: Any = None
        self._lock = threading.Lock()

    def splits(self, content: bytes) -> bool:
        try:
            return pdf_page_count(content) > self.pages_per_task
        except Exception:  # noqa: BLE001 - unreadable here is unreadable remotely
            return False

    def __call__(self, content: bytes, relative_path: str) -> list[str]:
        total = pdf_page_count(content)
        if total <= self.pages_per_task:
            return self._local(content)
        try:
            pool = self._worker_pool()
        except RemoteWorkerError as exc:
            logger.warning("Reading %s locally: %s", relative_path, exc)
            return self._local(content)
        ranges = [
            (first, min(first + self.pages_per_task, total))
            for first in range(0, total, self.pages_per_task)
        ]
        started = time.monotonic()
        inflight = _remote_inflight_batches(
            self.max_parallel_files, len(ranges), len(self.urls), self.max_inflight
        )
        with ThreadPoolExecutor(
            max_workers=inflight,
            thread_name_prefix="pheasant-pdf-pages",
        ) as executor:
            read = cancel_scope.propagate(
                lambda span: self._read(pool, content, relative_path, *span)
            )
            parts = list(executor.map(read, ranges))
        logger.info(
            "Read %d pages of %s in %d ranges on the worker fleet in %.1fs",
            total,
            relative_path,
            len(ranges),
            time.monotonic() - started,
        )
        return [page for part in parts for page in part]

    def _read(self, pool: Any, content: bytes, relative_path: str, first: int, stop: int):
        cancel_scope.check()
        try:
            deadline = time.monotonic() + self.timeout
            if self.math:
                return pool.extract_pages(content, first, stop, deadline=deadline, math=True)
            return pool.extract_pages(content, first, stop, deadline=deadline)
        except Exception as exc:  # noqa: BLE001 - the fleet is an optimization
            cancel_scope.check()
            logger.warning(
                "Reading pages %d-%d of %s locally: %s", first + 1, stop, relative_path, exc
            )
            return self._local(content, first, stop)

    def _local(self, content: bytes, first: int = 0, stop: int | None = None) -> list[str]:
        if self.math:
            return pdf_page_texts(content, first, stop, math=True)
        return (
            pdf_page_texts(content)
            if first == 0 and stop is None
            else pdf_page_texts(content, first, stop)
        )

    def _worker_pool(self) -> Any:
        with self._lock:
            if self._pool is None:
                token = configured_token(self.token_env, self.identity)
                if self._pool_factory is not None:
                    self._pool = self._pool_factory(self.urls, token)
                else:
                    from pheasant.sync.worker_pool import WorkerPool

                    self._pool = WorkerPool(
                        self.urls, token, timeout=self.timeout, transport_name=self.transport
                    )
            return self._pool

    def close(self) -> None:
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.close()


def remote_pdf_pages(config: Any) -> RemotePdfPages | None:
    concurrency = config.sync.concurrency
    urls = list(concurrency.remote_worker_urls or [])
    pages_per_task = int(getattr(concurrency, "remote_worker_pdf_pages_per_task", 0) or 0)
    if str(concurrency.file_executor or "").lower() != "remote" or not urls or pages_per_task <= 0:
        return None
    return RemotePdfPages(
        urls,
        concurrency.remote_worker_token_env,
        pages_per_task=pages_per_task,
        timeout=float(concurrency.remote_worker_timeout_seconds or 120),
        max_parallel_files=int(concurrency.max_parallel_files or 1),
        max_inflight=int(getattr(concurrency, "remote_worker_max_inflight_batches", 0) or 0),
        transport=str(concurrency.worker_transport or "http").lower(),
        math=math_enabled(getattr(getattr(config, "ingestion", None), "extractor", None)),
        identity=getattr(getattr(config, "security", None), "service_identity", None),
    )


def attach_fleet_pages(extractor: Any, config: Any) -> Any:
    if extractor is None or getattr(extractor, "pdf_pages", False) is not None:
        return extractor
    with _ATTACH_LOCK:
        if extractor.pdf_pages is None:
            extractor.pdf_pages = remote_pdf_pages(config)
    return extractor


def reads_locally(extractor: Any, relative_path: str, content: bytes) -> bool:
    provider = getattr(extractor, "pdf_pages", None)
    return (
        isinstance(provider, RemotePdfPages)
        and Path(relative_path).suffix.lower() == ".pdf"
        and provider.splits(content)
    )
