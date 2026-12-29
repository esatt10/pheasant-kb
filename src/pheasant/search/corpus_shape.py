from __future__ import annotations

import logging
import threading
import time
import weakref
from collections.abc import Callable
from contextvars import copy_context
from typing import Any

from pheasant.persistence import cache_key, time_travel, workspace_scope

logger = logging.getLogger(__name__)

VOCABULARY_SECONDS = 600.0

VOCABULARIES_HELD = 256

COUNT_SECONDS = 60.0

PLAN_VOCABULARY = 24

_lock = threading.Lock()
_vocabulary: dict[tuple, tuple[float, list[tuple[str, int]]]] = {}
_refreshing: set[tuple] = set()
_counts: dict[tuple, tuple[float, Any, Any]] = {}


def _database_key(state: Any) -> tuple:
    path = getattr(state, "path", None)
    if path is not None:
        return ("path", str(path))
    backend = getattr(state, "backend", None)
    dsn = getattr(backend, "dsn", None)
    if dsn:
        return ("dsn", str(dsn))
    return ("object", cache_key.of(backend if backend is not None else state))


def vocabulary(state: Any, limit: int) -> list[tuple[str, int]]:
    from pheasant.search.text_store import corpus_vocabulary

    if time_travel.bound() is not None:
        return []
    key = (
        _database_key(state),
        workspace_scope.bound(),
        workspace_scope.request_principal(),
        int(limit),
    )

    def read() -> list[tuple[str, int]]:
        return corpus_vocabulary(state, limit)

    with _lock:
        held = _vocabulary.get(key)
        stale = held is not None and time.monotonic() - held[0] >= VOCABULARY_SECONDS
        start = stale and key not in _refreshing
        if start:
            _refreshing.add(key)
    if held is None:
        terms = list(read())
        with _lock:
            if len(_vocabulary) >= VOCABULARIES_HELD:
                _vocabulary.clear()
            _vocabulary[key] = (time.monotonic(), terms)
        return list(terms)
    if start:
        threading.Thread(
            target=copy_context().run,
            args=(_refresh, key, read),
            name="pheasant-corpus-vocabulary",
            daemon=True,
        ).start()
    return list(held[1])


def _refresh(key: tuple, compute: Callable[[], list[tuple[str, int]]]) -> None:
    try:
        terms = list(compute())
        with _lock:
            _vocabulary[key] = (time.monotonic(), terms)
    except Exception:  # noqa: BLE001 - the held copy keeps serving
        logger.debug("corpus vocabulary refresh failed", exc_info=True)
    finally:
        with _lock:
            _refreshing.discard(key)


def counted(owner: Any, name: str, compute: Callable[[], Any]) -> Any:
    try:
        ref = weakref.ref(owner)
    except TypeError:
        return compute()
    key = (name, id(owner))
    with _lock:
        held = _counts.get(key)
        if held is not None and held[1]() is owner and time.monotonic() - held[0] <= COUNT_SECONDS:
            return held[2]
    value = compute()
    with _lock:
        for stale in [k for k, (_, r, _) in _counts.items() if r() is None]:
            del _counts[stale]
        _counts[key] = (time.monotonic(), ref, value)
    return value


def vector_count(store: Any) -> int:
    snapshot = getattr(getattr(store, "_resident", None), "_snapshot", None)
    if snapshot is not None:
        return int(snapshot.live)
    return int(counted(store, "vector_count", store.count))


def forget() -> None:
    with _lock:
        _vocabulary.clear()
        _refreshing.clear()
        _counts.clear()
