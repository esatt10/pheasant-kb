"""Everything outside the index, asked as one arm: live sources and the web.

The hybrid search has one slot for results that are not stored here
(``live``): it calls ``run(query, max_results)`` beside the text, vector and
graph arms and fuses what comes back by rank. :class:`OutsideQuery` fills that
slot with both outside arms at once, so a search waits for the slower of the
two rather than their sum, and the fusion sees one ranked list with each
answer's best hit from each arm near the top.

It keeps :class:`~pheasant.federation.arm.LiveQuery`'s interface (``local``,
``names``, ``run``, ``summary``), so nothing that takes a live query changes,
and an answer with no live source and no web is never given one.
"""

from __future__ import annotations

import contextvars
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as wait_for
from typing import Any


class OutsideQuery:
    """One answer's live sources (or none) and its web arm."""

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
        """The live sources' summary; ``None`` with none, so an answer that
        asked only the web carries no ``live`` block (its ``web`` block says it)."""

        return self.live.summary() if self.live is not None else None


def interleave(*lists: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One list, rank by rank: each arm's first hit, then each one's second."""

    merged: list[dict[str, Any]] = []
    for rank in range(max((len(hits) for hits in lists), default=0)):
        merged.extend(hits[rank] for hits in lists if rank < len(hits))
    for rank, hit in enumerate(merged, 1):
        hit["rank"] = rank
    return merged
