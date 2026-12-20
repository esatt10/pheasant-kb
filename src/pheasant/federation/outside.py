from __future__ import annotations

import contextvars
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as wait_for
from typing import Any


class OutsideQuery:
    def __init__(self, live: Any | None, web: Any) -> None:
        self.live = live
        self.web = web
        self.local = True if live is None else bool(live.local)

    @property
    def names(self) -> list[str]:
        return list(self.live.names) if self.live is not None else []

    @property
    def calls(self) -> list[dict[str, Any]]:
        return list(self.live.calls) if self.live is not None else []

    def run(self, query: str, max_results: int) -> tuple[list[dict], list[dict]]:
        if not str(query or "").strip():
            return [], []
        if self.live is None:
            return self.web.run(query, max_results)
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pheasant-web")
        try:
            future = pool.submit(contextvars.copy_context().run, self.web.run, query, max_results)
            live_hits, report = self.live.run(query, max_results)
            done, _late = wait_for([future], timeout=max(1.0, self.web.budget.remaining_seconds()))
            web_hits = future.result()[0] if done else []
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        return interleave(live_hits, web_hits), report

    def summary(self) -> dict[str, Any] | None:
        return self.live.summary() if self.live is not None else None


def interleave(*lists: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for rank in range(max((len(hits) for hits in lists), default=0)):
        merged.extend(hits[rank] for hits in lists if rank < len(hits))
    for rank, hit in enumerate(merged, 1):
        hit["rank"] = rank
    return merged
