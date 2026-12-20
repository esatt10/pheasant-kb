from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any

_SEARCHER_LOCK = threading.Lock()


def run(
    engine: Any, source: str, mode: str, first: Any, on_progress: Any, enrich: str, traced: Any
) -> Any:
    engine._follow_ups.discard(source)
    follow = traced(
        source,
        "incremental",
        on_progress,
        lambda hook: engine._sync_source(
            source, "incremental", on_progress=hook, enrich=enrich, _follow_up=True
        ),
    )
    engine._follow_ups.discard(source)
    return merge(first, follow, mode)


def merge(first: Any, follow: Any, mode: str) -> Any:
    return replace(
        follow,
        indexed_artifacts=follow.indexed_artifacts + first.indexed_artifacts,
        details={
            **follow.details,
            "follow_up": {
                "first_pass": {
                    "mode": mode,
                    "status": first.status,
                    "indexed_artifacts": first.indexed_artifacts,
                    "skipped_artifacts": first.skipped_artifacts,
                }
            },
        },
    )


def region_searcher(engine: Any) -> Any:
    from pheasant.search.hybrid import HybridSearch
    from pheasant.search.ranking import resolver_for
    from pheasant.search.text_store import SearchStore

    with _SEARCHER_LOCK:
        searcher = getattr(engine, "_region_searcher", None)
        if searcher is None:
            searcher = engine._region_searcher = HybridSearch(
                SearchStore(engine.state, ranking=resolver_for(engine.config, engine.state)),
                vector=engine.vector_searcher(),
                wasm_relationship_search=engine.config.search.wasm_relationship_search,
                usage_tracking=False,
                observed=False,
            )
        return searcher
