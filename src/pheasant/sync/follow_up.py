"""One more pass for a connector that needs what its first one committed.

A connector may read the region while it lists (``region_searcher``) and set
``follow_up`` when items it produced can only be finished from the index the
pass is about to commit: GTM describes a company from its indexed pages. The
engine then runs exactly one incremental pass more, told so by
``following_up``, and never a chain of them; unchanged items cost nothing, so
it rewrites only what changed. The result reports the first pass under
``details.follow_up``.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any

_SEARCHER_LOCK = threading.Lock()


def run(
    engine: Any, source: str, mode: str, first: Any, on_progress: Any, enrich: str, traced: Any
) -> Any:
    """Run the one follow-up pass the first pass's connector asked for."""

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
    """The follow-up pass's result, carrying what the first one indexed."""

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
    """The region's text and vector search, for a connector reading what is indexed.

    One per engine, so its query-embedding cache spans every connector and
    every company a sync describes. No graph arm: a connector reads the
    passages of the documents it owns, while this process may be writing the
    graph.
    """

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
                # Nobody asked these: they must not move the stage rates.
                observed=False,
            )
        return searcher
