from __future__ import annotations

import copy
import logging
import threading
from typing import Any

from pheasant.search import corpus_shape
from pheasant.security import workers

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 30.0

WARM_QUERY = "knowledge base overview"


def quiet_copy(search: Any) -> Any:
    quiet = copy.copy(search)
    quiet.usage_tracking = False
    quiet.stage_sample_rate = 0.0
    quiet.observed = False
    return quiet


def start(
    search: Any,
    knowledge_base: str,
    *,
    interval: float = INTERVAL_SECONDS,
    stop: threading.Event | None = None,
) -> threading.Thread:
    stop = stop or threading.Event()

    quiet = quiet_copy(search)
    embedder = getattr(getattr(search, "vector", None), "embedder", None)
    state = getattr(getattr(search, "store", None), "state", None)

    def vocabulary() -> None:
        if state is not None:
            try:
                corpus_shape.vocabulary(state, corpus_shape.PLAN_VOCABULARY)
            except Exception:  # noqa: BLE001 - as below
                logger.debug("keep-warm: corpus vocabulary failed", exc_info=True)

    def warm_path() -> None:
        ping = getattr(embedder, "ping", None)
        if callable(ping):
            try:
                ping()
            except Exception:  # noqa: BLE001 - a missed beat costs one window
                logger.debug("keep-warm: provider ping failed", exc_info=True)
        try:
            quiet.search_context(knowledge_base, WARM_QUERY, mode="hybrid", max_results=5)
        except Exception:  # noqa: BLE001 - as above
            logger.debug("keep-warm: canned search failed", exc_info=True)

    def beat() -> None:
        from pheasant.telemetry.usage import channel

        with channel("internal"):
            _beat()

    def _beat() -> None:
        if state is not None:
            from pheasant.persistence.prewarm import warm_search_relations

            warm_search_relations(state)
        if stop.is_set():
            return
        vocabulary()
        warm_path()
        while not stop.wait(interval):
            vocabulary()
            warm_path()

    thread = threading.Thread(
        target=workers.running_as(workers.WARM, beat), name="pheasant-keep-warm", daemon=True
    )
    thread.start()
    return thread
