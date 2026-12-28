from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass, replace
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request

from pheasant import foundry
from pheasant.assistant.providers import note_model_used
from pheasant.connections import secret
from pheasant.request_budget import record_active_timing, remaining_seconds
from pheasant.search.embedding_client import send
from pheasant.telemetry import spend_hold
from pheasant.telemetry.spans import instrument
from pheasant.telemetry.spend import GUARD
from pheasant.telemetry.usage import METER, RERANK

logger = logging.getLogger(__name__)

_PERMANENT = frozenset({401, 403, 404})
_UNAVAILABLE: set[tuple[str, str]] = set()
_LOCK = threading.Lock()


@instrument("http.rerank", attributes={"server.service": "rerank"}, require_parent=True)
def _transport(request: Request, timeout: float) -> bytes:
    return send(request, timeout)


def reset_circuit() -> None:
    with _LOCK:
        _UNAVAILABLE.clear()


@dataclass(frozen=True)
class Reranker:
    model: str
    base_url: str
    api_key_env: str
    candidates: int = 20
    max_queries: int = 4
    passage_chars: int = 4000
    timeout: float = 2.5

    @property
    def on_foundry(self) -> bool:
        return foundry.is_foundry_url(self.base_url)

    @property
    def endpoint(self) -> str:
        if self.on_foundry:
            return foundry.rerank_url(self.base_url)
        return f"{self.base_url.rstrip('/')}/rerank"

    @property
    def available(self) -> bool:
        with _LOCK:
            return (self.endpoint, self.model) not in _UNAVAILABLE

    def covers(self, queries: list[str]) -> bool:
        return self.available and 0 < len(queries) <= self.max_queries

    def _billed(self, data: dict[str, Any]) -> Any:
        if self.on_foundry:
            return ((data.get("meta") or {}).get("billed_units") or {}).get("input_tokens")
        return (data.get("usage") or {}).get("total_tokens")

    def order(self, query: str, documents: list[str]) -> list[int]:
        GUARD.check()
        left = remaining_seconds()
        timeout = self.timeout if left is None else min(self.timeout, left)
        if timeout <= 0:
            raise TimeoutError("no time left to rerank")
        body = {
            "model": self.model,
            "query": query,
            "documents": documents,
            "top_n" if self.on_foundry else "top_k": len(documents),
        }
        headers = {"Content-Type": "application/json", "User-Agent": "pheasant/0.1"}
        headers.update(foundry.credential_headers(self.endpoint, secret(self.api_key_env) or ""))
        request = Request(
            self.endpoint, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST"
        )
        started = time.perf_counter()
        try:
            with spend_hold.hold(RERANK, self.model, request_bytes=len(request.data or b"")):
                data = json.loads(_transport(request, timeout))
                METER.model_call(RERANK, self.model, self._billed(data))
        except HTTPError as exc:
            if exc.code in _PERMANENT:
                with _LOCK:
                    _UNAVAILABLE.add((self.endpoint, self.model))
            raise
        finally:
            record_active_timing("rerank_request", time.perf_counter() - started, model=self.model)
        note_model_used(self.model)
        order = [int(item["index"]) for item in data["results" if self.on_foundry else "data"]]
        if sorted(order) != list(range(len(documents))):
            raise ValueError("the reranker did not return every passage once")
        return order


def from_config(config: Any) -> Reranker | None:
    settings = getattr(getattr(config, "assistant", None), "reranker", None)
    if settings is None or settings.mode == "off":
        return None
    if not foundry.is_foundry_url(settings.base_url) and not secret(settings.api_key_env):
        return None
    return Reranker(
        model=settings.model,
        base_url=settings.base_url,
        api_key_env=settings.api_key_env,
        candidates=int(settings.candidates),
        max_queries=int(settings.max_queries),
        passage_chars=int(settings.passage_chars),
        timeout=float(settings.timeout_seconds),
    )


def _texts(state: Any, passages: list[Any], limit: int) -> list[str]:
    ids = list(dict.fromkeys(str(p.chunk_id) for p in passages if p.chunk_id))
    whole: dict[str, str] = {}
    if state is not None and ids:
        marks = ",".join("?" * len(ids))
        rows = state.rows(f"SELECT id, text FROM chunks WHERE id IN ({marks})", tuple(ids))
        whole = {str(row["id"]): str(row["text"] or "") for row in rows}
    found = []
    for passage in passages:
        text = whole.get(str(passage.chunk_id)) or passage.snippet
        heading = "\n".join(part for part in (passage.title, passage.heading_path) if part)
        found.append(f"{heading}\n{text}"[:limit])
    return found


def _pool(batches: list[list[Any]], candidates: int) -> tuple[list[Any], list[Any]]:
    ranked: dict[str, tuple[int, Any]] = {}
    pinned: dict[str, Any] = {}
    for batch in batches:
        for rank, passage in enumerate(batch):
            key = passage.key()
            if passage.raw.get("origin") in ("attachment", "correction"):
                pinned.setdefault(key, passage)
                continue
            held = ranked.get(key)
            if held is None:
                ranked[key] = (rank, passage)
                continue
            better = passage if passage.score > held[1].score else held[1]
            modes = dict.fromkeys([*held[1].mode.split("+"), *passage.mode.split("+")])
            ranked[key] = (min(rank, held[0]), replace(better, mode="+".join(modes)))
    ordered = sorted(ranked.values(), key=lambda item: item[0])
    return [passage for _, passage in ordered][:candidates], list(pinned.values())


def rerank_batches(
    reranker: Reranker,
    state: Any,
    queries: list[str],
    batches: dict[int, list[list[Any]]],
    keep: int,
) -> tuple[list[list[Any]], list[dict[str, Any]]]:
    def one(index: int) -> tuple[list[Any], dict[str, Any]]:
        started = time.perf_counter()
        pool, pinned = _pool(batches[index], max(reranker.candidates, keep))
        timing: dict[str, Any] = {
            "mode": "rerank",
            "phase": "rerank",
            "query_index": index,
            "query_label": f"query {index + 1}",
            "passages": len(pool),
        }
        chosen = pool
        if len(pool) > 1:
            try:
                texts = _texts(state, pool, reranker.passage_chars)
                chosen = [pool[place] for place in reranker.order(queries[index], texts)]
            except Exception as exc:  # noqa: BLE001 - the fused order still answers
                timing.update(failed=True, error_type=type(exc).__name__)
                logger.warning("reranking skipped (%s); kept the fused order", type(exc).__name__)
        scores = sorted((passage.score for passage in pool), reverse=True)
        chosen = [replace(p, score=s) for p, s in zip(chosen, scores, strict=True)][:keep]
        timing["duration_seconds"] = time.perf_counter() - started
        return [*pinned, *chosen], timing

    indexes = sorted(batches)
    if len(indexes) == 1:
        results = [one(indexes[0])]
    else:
        with ThreadPoolExecutor(max_workers=len(indexes)) as pool:
            jobs = [pool.submit(copy_context().run, one, index) for index in indexes]
            results = [job.result() for job in jobs]
    return [passages for passages, _ in results], [timing for _, timing in results]
